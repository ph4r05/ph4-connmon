#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import asyncio
import collections
import copy
import json
import logging
import os
import platform
import signal
import threading
import time
from datetime import datetime
from typing import List

import coloredlogs
from ph4monitlib import coalesce, defvalkey, jsonpath
from ph4monitlib.flaky import FlapFilter
from ph4monitlib.mute import Mute
from ph4monitlib.net import is_port_listening, test_port_open
from ph4monitlib.notif import NotifyEmail
from ph4monitlib.tbot import TelegramBot
from ph4monitlib.utils import load_config_file
from ph4monitlib.worker import AsyncWorker, Worker
from ph4runner import install_sarge_filter, try_fnc
from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from ph4connmon.openvpn import is_openvpn_answering
from ph4connmon.report import change_line, conn_health, full_report

logger = logging.getLogger(__name__)
coloredlogs.install(level=logging.INFO)
# httpx logs each request URL at INFO, and the Telegram URL contains the bot token
logging.getLogger("httpx").setLevel(logging.WARNING)


class ConnectionMonit:
    def __init__(self):
        self.args = {}
        self.config = {}

        self.watching_connections = []
        self.email_notif_recipients = []
        self.report_interval_fast = 20
        self.report_interval_slow = 5 * 60
        self.conn_timeout = 5.0

        self.is_running = True
        self.worker = Worker(running_fnc=lambda: self.is_running)
        self.asyncWorker = AsyncWorker(running_fnc=lambda: self.is_running)
        self.notifier_email = NotifyEmail()
        self.notifier_telegram = TelegramBot(timeout=15)

        self.main_loop = None
        self.status_thread = None
        self.status_thread_last_check = 0
        self.last_con_status = None
        self.last_con_status_time = 0
        self.start_error = None

        self.last_conn_report_txt = None
        self.last_conn_status_change = 0
        self.time_last_report = 0
        self.last_norm_report = 0

        self.event_log_deque = collections.deque([], 5_000)
        self.log_report_len = 12
        self.do_email_reports = True
        self.start_time = 0

        self.mute_email = Mute()
        self.mute_telegram = Mute()
        self.flap_filter = FlapFilter()
        self.conn_states = {}  # last state of each connection: text, health, app
        self.check_cache = {}  # results of connections with a check interval

    def argparser(self):
        parser = argparse.ArgumentParser(description="Tunnel monitoring")

        parser.add_argument("--debug", dest="debug", action="store_const", const=True, help="enables debug mode")
        parser.add_argument("-c", "--config", dest="config", help="Config file to load")
        parser.add_argument("-u", "--users", dest="users", nargs=argparse.ZERO_OR_MORE, help="Allowed user names")
        parser.add_argument(
            "--user-ids", dest="user_ids", nargs=argparse.ZERO_OR_MORE, type=int, help="Allowed user IDs"
        )
        parser.add_argument(
            "-t", "--chat-id", dest="chat_ids", nargs=argparse.ZERO_OR_MORE, type=int, help="Pre-Registered chat IDs"
        )
        parser.add_argument("-l", "--log", dest="json_log", help="File where to store JSON logs from events")
        return parser

    def load_config(self):
        self.notifier_telegram.bot_apikey = os.getenv("BOT_APIKEY", None)

        if not self.args.config:
            return

        try:
            self.config = load_config_file(self.args.config)

            bot_apikey = jsonpath("$.bot_apikey", self.config, True)
            if not self.notifier_telegram.bot_apikey:
                self.notifier_telegram.bot_apikey = bot_apikey

            bot_enabled = coalesce(jsonpath("$.bot_enabled", self.config, True), True)
            self.notifier_telegram.disabled = not bot_enabled

            allowed_usernames = jsonpath("$.allowed_usernames", self.config, True)
            if allowed_usernames:
                self.notifier_telegram.allowed_usernames += allowed_usernames

            allowed_userids = jsonpath("$.allowed_userids", self.config, True)
            if allowed_userids:
                self.notifier_telegram.allowed_userids += allowed_userids

            registered_chat_ids = jsonpath("$.registered_chat_ids", self.config, True)
            if registered_chat_ids:
                self.notifier_telegram.registered_chat_ids += registered_chat_ids

            email_notif_recipients = jsonpath("$.email_notif_recipients", self.config, True)
            if email_notif_recipients:
                self.email_notif_recipients += email_notif_recipients

            self.notifier_email.server = jsonpath("$.email_server", self.config, True)
            self.notifier_email.user = jsonpath("$.email_user", self.config, True)
            self.notifier_email.passwd = jsonpath("$.email_pass", self.config, True)
            self.watching_connections = jsonpath("$.watching_tunnels", self.config, True) or []
            self.flap_filter.max_changes = coalesce(jsonpath("$.flap_max_changes", self.config, True), 5)
            self.flap_filter.settle = 60 * coalesce(jsonpath("$.flap_settle_minutes", self.config, True), 15)

        except Exception as e:
            logger.error("Could not load config %s at %s" % (e, self.args.config), exc_info=e)

    def _stop_app_on_signal(self):
        logger.info("Signal received")
        self._stop()

    def _stop(self):
        self.is_running = False
        self.asyncWorker.stop()
        self.worker.stop()

    async def astop(self):
        self._stop()

    def init_signals(self):
        stop_signals = (signal.SIGINT, signal.SIGTERM, signal.SIGABRT) if platform.system() != "Windows" else []
        loop = asyncio.get_event_loop()
        for sig in stop_signals or []:
            loop.add_signal_handler(sig, self._stop_app_on_signal)

    def init_bot(self):
        self.notifier_telegram.init_bot()
        self.notifier_telegram.add_help_commands(
            [
                "/status - brief status",
                "/details - status with versions and reasons",
                "/full_status - all results of the checks as JSON",
                "/log - log of latest events",
                "/noemail - disable email reporting",
                "/doemail - enable email reporting",
                "/mute_email <time> - mute email notifications, e.g. for 30s, 10m, 2h or 1d",
                "/unmute_email - unmute email notifications",
                "/mute_tel <time> - mute telegram notifications",
                "/unmute_tel - unmute telegram notifications",
                "/restart - restart the monitor",
            ]
        )

        status_handler = CommandHandler("status", self.bot_cmd_status)
        details_handler = CommandHandler("details", self.bot_cmd_details)
        full_status_handler = CommandHandler("full_status", self.bot_cmd_full_status)
        log_handler = CommandHandler("log", self.bot_cmd_log)
        noemail_handler = CommandHandler("noemail", self.bot_cmd_noemail)
        doemail_handler = CommandHandler("doemail", self.bot_cmd_doemail)
        mute_email_handler = CommandHandler("mute_email", self.bot_cmd_mute_email)
        unmute_email_handler = CommandHandler("unmute_email", self.bot_cmd_unmute_email)
        mute_telegram_handler = CommandHandler("mute_tel", self.bot_cmd_mute_telegram)
        unmute_telegram_handler = CommandHandler("unmute_tel", self.bot_cmd_unmute_telegram)
        restart_handler = CommandHandler("restart", self.bot_cmd_restart_telegram)

        self.notifier_telegram.add_handlers(
            [
                status_handler,
                details_handler,
                full_status_handler,
                log_handler,
                noemail_handler,
                doemail_handler,
                mute_email_handler,
                unmute_email_handler,
                mute_telegram_handler,
                unmute_telegram_handler,
                restart_handler,
            ]
        )

    async def start_bot_async(self):
        self.init_bot()
        await self.notifier_telegram.start_bot_async()

    async def stop_bot(self):
        await self.notifier_telegram.stop_bot_async()

    def start_worker_thread(self):
        self.worker.start_worker_thread()

    def start_status_thread(self):
        def status_internal():
            logger.info("Starting status thread")
            while self.is_running:
                try:
                    t = time.time()
                    if t - self.status_thread_last_check < 2.5:
                        continue

                    r = self.check_connections_state()
                    self.last_con_status = r or dict()
                    self.last_con_status_time = t
                    self.status_thread_last_check = t
                    self.last_con_status["meta.time_check"] = t
                    self.last_con_status["meta.dt_check"] = datetime.now().strftime("%Y-%m-%d, %H:%M:%S")
                    self.on_new_conn_state(self.last_con_status)

                except Exception as e:
                    logger.error(f"Status thread exception: {e}", exc_info=e)
                    time.sleep(0.5)
                finally:
                    time.sleep(0.1)
            logger.info("Stopping status thread")

        self.status_thread = threading.Thread(target=status_internal, args=())
        self.status_thread.daemon = False
        self.status_thread.start()

    def main(self):
        install_sarge_filter()
        logger.debug("App started")

        parser = self.argparser()
        self.args = parser.parse_args()
        if self.args.debug:
            coloredlogs.install(level=logging.DEBUG)

        self.notifier_telegram.allowed_usernames = self.args.users or []
        self.notifier_telegram.allowed_userids = self.args.user_ids or []
        self.notifier_telegram.registered_chat_ids = self.args.chat_ids or []

        self.load_config()
        self.notifier_telegram.registered_chat_ids_set = set(self.notifier_telegram.registered_chat_ids)

        # Async switch
        try:
            self.main_loop = asyncio.get_event_loop()
        except Exception:
            self.main_loop = asyncio.new_event_loop()
            logger.info(f"Created new runloop {self.main_loop}")

        self.main_loop.set_debug(bool(self.args.debug))
        try:
            self.main_loop.run_until_complete(self.main_async())
        finally:
            # Non-daemon threads check this flag. If it stays set after a crash, the process hangs around without
            # the Telegram bot and systemd never restarts it.
            self.is_running = False

    async def main_async(self):
        logger.info("Async main started")
        try:
            self.init_signals()
            self.start_worker_thread()
            self.start_status_thread()

            await self.notifier_telegram.start_with_retry(self.start_bot_async)

            if self.start_error:
                logger.error(f"Cannot continue, start error: {self.start_error}")
                raise self.start_error

            self.start_time = time.time()
            r = await self.main_handler()

        finally:
            await self.stop_bot()

        return r

    async def bot_cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._reply_status("status", False, update, context)

    async def bot_cmd_details(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._reply_status("details", True, update, context)

    async def _reply_status(self, cmd, detailed, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper(cmd, update, context) as hlp:
            if not hlp.auth_ok:
                return

            if not self.last_con_status:
                await hlp.reply_msg("No status yet, the first check is still running")
                return

            r = self.gen_message(self.last_con_status, detailed=detailed)
            status_age = time.time() - self.last_con_status_time
            logger.info(f"Sending {cmd} response with age {status_age} s: \n{r}")
            age_icon = "⚠️ " if status_age > 60 else ""
            await hlp.reply_msg(f"{r}\n\n{age_icon}Checked {status_age:.0f} s ago")

    async def bot_cmd_full_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("full_status", update, context) as hlp:
            if not hlp.auth_ok:
                return

            r = self.last_con_status
            status_age = time.time() - self.last_con_status_time
            logger.info(f"Sending status response with age {status_age} s: {self.last_con_status}")
            await hlp.reply_msg(f"Status: {json.dumps(r, indent=2)}, {'%.2f' % status_age} s old")

    async def bot_cmd_log(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("log", update, context) as hlp:
            if not hlp.auth_ok:
                return

            last_log = list(self.event_log_deque)[-self.log_report_len :]
            lines = [f'{x["time_fmt"]}\n{x["msg"]}' for x in last_log]
            await hlp.reply_msg("\n\n".join(["📋 Latest events:" if lines else "📋 No events yet"] + lines))

    async def bot_cmd_noemail(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("noemail", update, context) as hlp:
            if not hlp.auth_ok:
                return

            self.do_email_reports = False
            await hlp.reply_msg("OK")

    async def bot_cmd_doemail(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("doemail", update, context) as hlp:
            if not hlp.auth_ok:
                return

            self.do_email_reports = True
            await hlp.reply_msg("OK")

    async def bot_cmd_mute_email(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("mute_email", update, context) as hlp:
            if not hlp.auth_ok:
                return

            await hlp.cmd_mute(self.mute_email, "email notifications")

    async def bot_cmd_unmute_email(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("unmute_email", update, context) as hlp:
            if not hlp.auth_ok:
                return

            self.mute_email.unmute()
            await hlp.reply_msg("OK: unmuted email notifications")

    async def bot_cmd_mute_telegram(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("mute_tel", update, context) as hlp:
            if not hlp.auth_ok:
                return

            await hlp.cmd_mute(self.mute_telegram, "telegram notifications")

    async def bot_cmd_unmute_telegram(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("unmute_tel", update, context) as hlp:
            if not hlp.auth_ok:
                return

            self.mute_telegram.unmute()
            await hlp.reply_msg("OK: unmuted telegram notifications")

    async def bot_cmd_restart_telegram(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.notifier_telegram.handler_helper("restart", update, context) as hlp:
            if not hlp.auth_ok:
                return

            if time.time() - (self.start_time or 0) <= 60:
                await hlp.reply_msg("Too soon after the start, please wait a bit")
                return

            await hlp.reply_msg("Restarting...")
            self.asyncWorker.enqueue_on_main(self.astop(), self.main_loop)

    async def main_handler(self):
        await self.asyncWorker.work()
        logger.info("Main thread finishing")

    async def send_telegram_notif(self, notif):
        await self.notifier_telegram.send_telegram_notif(notif)

    def send_telegram_notif_on_main(self, notif):
        # asyncio.run_coroutine_threadsafe(self.send_telegram_notif(notif), self.main_loop)
        self.asyncWorker.enqueue_on_main(self.send_telegram_notif(notif), self.main_loop)

    def add_log(self, msg, mtype="-"):
        time_fmt = datetime.now().strftime("%Y-%m-%d, %H:%M:%S")
        time_now = time.time()

        self.event_log_deque.append({"time": time_now, "time_fmt": time_fmt, "mtype": mtype, "msg": msg})

    @staticmethod
    def conn_key(conn):
        return f'{conn["name"]} @ {conn["host"]}:{conn["port"]}'

    @staticmethod
    def is_reported(conn):
        """False for connections that are only shown in the messages, their changes do not send any"""
        return defvalkey(conn, "report", True) is not False

    def on_new_conn_state(self, r):
        t = time.time()
        report = self.gen_report(r)

        if self.last_conn_report_txt != report:
            report_extended = self.gen_report(r, extended=True)
            old_state_change = self.last_conn_status_change
            logger.info(
                f"Detected conn change detected, last state change: {t - old_state_change}, report: \n{report_extended}"
            )
            self.last_conn_report_txt = report
            self.last_conn_status_change = t

            self.add_log_rec(
                {
                    "evt": "con-event",
                    "report_ext": report_extended,
                    "state": r,
                    "time_last_report": self.time_last_report,
                }
            )

        # Each connection is filtered separately, so that a flapping one does not hide a failure of another one
        do_report = False
        notes = []
        for conn in filter(self.is_reported, r["connections"]):
            key = self.conn_key(conn)
            changes = self.flap_filter.change_count(key)
            state = self.gen_conn_report(conn)
            old_state, old_health, old_app = self.conn_states.get(key, (None, None, None))
            headline = change_line(conn, old_health, old_app)
            if state != old_state:
                self.conn_states[key] = (state, conn_health(conn), defvalkey(conn["check_res"], "app"))
                self.add_log(headline, mtype="conn-change")  # flapping connections too
            event = self.flap_filter.update(key, state, t)
            if event is None:
                continue

            do_report = True
            if event == FlapFilter.CHANGED and old_state is not None:  # no headline for the first state after the start
                notes.append(headline)
            elif event == FlapFilter.FLAPPING:
                notes.append(
                    f'🔁 {conn["name"]} is FLAPPING, {self.flap_filter.change_count(key)} changes in the last hour. '
                    f"No more messages about it until it is stable for {self.flap_filter.settle / 60:g} min."
                )
            elif event == FlapFilter.SETTLED:
                notes.append(f"{change_line(conn)}, STABLE AGAIN after {changes} changes")

        if not do_report:
            return

        for note in notes:
            logger.info(note)
        # Generated here, after the filter has decided which connections are flapping
        txt_msg = self.gen_message(r, notes)

        if not self.mute_telegram.is_muted():
            self.send_telegram_notif_on_main(txt_msg)
        if self.do_email_reports:
            email_msg = f"{txt_msg}\n\n--- Details ---\n\n{self.gen_message(r, detailed=True)}"
            self.notify_via_email_async(email_msg, f'Conn change {datetime.now().strftime("%Y-%m-%d, %H:%M:%S")}')
        self.time_last_report = t

    def notify_via_email_async(self, txt_message: str, subject: str):
        self.worker.enqueue(lambda: self.notify_via_email(txt_message, subject))

    def notify_via_email(self, txt_message: str, subject: str):
        if not self.email_notif_recipients:
            return
        if not self.do_email_reports:
            return
        if self.mute_email.is_muted():
            logger.info(f"Email notifications are muted for {self.mute_email}")
            return
        return self.send_notify_email(self.email_notif_recipients, txt_message, subject)

    def send_notify_email(self, recipients: List[str], txt_message: str, subject: str):
        self.notifier_email.send_notify_email(recipients, txt_message, subject)

    def _get_tuple(self, key, dct):
        return key, dct[key]

    def check_connections_state(self):
        r = {"connections": copy.deepcopy(self.watching_connections), "check_pass": True}

        for idx, conn in enumerate(self.watching_connections):
            conn_type = conn["type"]
            if conn_type != "ssh":
                logger.warning(f"Unsupported conn type: {conn_type}")
                continue

            conn_obj = r["connections"][idx]
            conn_key = self.conn_key(conn)
            interval = defvalkey(conn, "interval", 0 if self.is_reported(conn) else 60)
            cached = defvalkey(self.check_cache, conn_key)
            if cached and time.time() - cached[0] < interval:
                conn_obj["check_res"] = cached[1]
                continue

            conn_obj["check_res"] = {}
            self.check_cache[conn_key] = (time.time(), conn_obj["check_res"])
            check_res = conn_obj["check_res"]

            host, port, _, app = conn["host"], conn["port"], conn["name"], conn["app"]
            is_local = host in ["127.0.0.1", "localhost", "::", ""]

            try:
                if app == "openvpn":
                    t = time.time()
                    check_res["open"] = is_openvpn_answering(host, port, timeout=self.conn_timeout)
                    check_res["attempts"] = 0
                    check_res["app"] = check_res["open"]
                    check_res["check_time"] = time.time() - t
                    r["check_pass"] = r["check_pass"] and check_res["open"]
                    continue

                if is_local:
                    listen_conn = is_port_listening(port)
                    check_res["local_listen"] = listen_conn is not None

                is_ssh = app == "ssh"
                is_http = app in ["http", "https"]

                read_header = is_ssh
                write_payload = None
                if is_http:
                    write_payload = "GET / HTTP/1.0\n\n".encode()

                t = time.time()
                is_open = test_port_open(
                    host, port, timeout=self.conn_timeout, read_header=read_header, write_payload=write_payload
                )
                check_res["open"] = is_open[0]
                check_res["attempts"] = is_open[1]
                check_res["check_time"] = time.time() - t
                open_data = is_open[2]

                check_res["app"] = None
                if not is_open:
                    check_res["app"] = None

                if is_open and is_ssh:
                    ssh_header = try_fnc(lambda open_data=open_data: str(open_data.decode().strip())[:50])
                    check_res["app"] = ssh_header

                if is_open and is_http:
                    # https: the plain request gets either an HTTP error or a TLS alert, both mean that the server answers
                    check_res["app"] = bool(open_data) and open_data.startswith((b"HTTP", b"\x15\x03"))

                if not is_open[0]:
                    r["check_pass"] = False

            except Exception as e:
                logger.warning(f"Exception checking connection {conn}: {e}", exc_info=e)
                check_res["test_pass"] = False
                check_res["test_status"] = str(e)
                r["check_pass"] = False

        return r

    def gen_message(self, status, headlines=None, detailed=False):
        conns = status["connections"]
        return full_report(
            [conn for conn in conns if self.is_reported(conn)],
            [conn for conn in conns if not self.is_reported(conn)],
            lambda conn: self.flap_filter.is_flapping(self.conn_key(conn)),
            headlines,
            detailed,
        )

    def gen_report(self, status, extended=False):
        """The extended report shows also optional connections, the basic one is used to detect changes"""
        conns = [conn for conn in status["connections"] if self.is_reported(conn)]
        if extended:
            conns += [conn for conn in status["connections"] if not self.is_reported(conn)]
        return "\n".join(self.gen_conn_report(conn, extended) for conn in conns)

    def gen_conn_report(self, conn, extended=False):
        host, port, name, ctype, app = conn["host"], conn["port"], conn["name"], conn["type"], conn["app"]
        check_res = conn["check_res"]
        attempts = f' ({defvalkey(check_res, "attempts", "-")}x)' if extended else ""
        elapsed = f', {"%.2f" % defvalkey(check_res, "check_time", 0)}s' if extended else ""
        optional = "" if self.is_reported(conn) else ", optional"
        flapping = ", FLAPPING" if extended and self.flap_filter.is_flapping(self.conn_key(conn)) else ""

        return (
            f"{name} @ {host}:{port} - {app} over {ctype}, "
            f'open: {defvalkey(check_res, "open", False)}{attempts}, '
            f'app: {defvalkey(check_res, "app", "?")}{elapsed}{optional}{flapping}'
        )

    def add_log_rec(self, rec):
        time_fmt = datetime.now().strftime("%Y-%m-%d, %H:%M:%S")
        time_now = time.time()
        return self.add_log_line(
            json.dumps(
                {
                    "time": time_now,
                    "time_fmt": time_fmt,
                    **rec,
                }
            )
        )

    def add_log_line(self, line):
        if not self.args.json_log:
            return
        try:
            with open(self.args.json_log, "a+") as fh:
                fh.write(line)
                fh.write("\n")
        except Exception as e:
            logger.warning(f"Error writing log to the file {e}", exc_info=e)


def main():
    monit = ConnectionMonit()
    monit.main()


if __name__ == "__main__":
    main()
