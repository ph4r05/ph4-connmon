# Connection monitoring

Simple tool to monitor the health of SSH tunnels.

## Use case
Assume you have several SSH tunnels set up from your home network to a remote server with a public IPv4, so you can easily reach back to your private network from the internet.

This monitoring tool can periodically tests health of the SSH tunnels and notifies you over Telegram or Email (or both) if anything changes, e.g., tunnel is not usable (e.g., in a case of connectivity loss in your home network or tunneled host being down / unresponsive).

## Setup

- pip-install this package `pip install -U ph4-connmon`
- Configure `config.json` according to [assets/config-example.json](assets/config-example.json)
- Configure notification channels, either
  - [Telegram bot](https://www.teleme.io/articles/create_your_own_telegram_bot?hl=en)
  - or Email sender (e.g., [Gmail](https://www.lifewire.com/get-a-password-to-access-gmail-by-pop-imap-2-1171882)) or both
- Run `assets/install.sh` to install `ph4connmon.service` systemd service
- Run `systemctl start ph4connmon.service`

## Flapping connections

A connection with more than 5 changes in an hour is reported as flapping once. Further changes are only logged, until the
connection keeps one state for 15 minutes. Then its final state is reported. Other connections are reported as usual.
Optional config: `"flap_max_changes": 5`, `"flap_settle_minutes": 15`.

## Optional connections

`"report": false` in the config of a connection: its state is a part of each message and of `/status`, but its changes do not
send any message or email. It is checked once in 60 seconds, change it with `"interval": <seconds>`.

```
home-vpn @ 127.0.0.1:2194 - openvpn over ssh, open: True (0x), app: True, 0.02s, optional
```

`"app": "openvpn"` checks an OpenVPN server that uses TCP, without logging in. It verifies that OpenVPN itself reacts, since an
open port of an SSH tunnel does not say that the service behind it runs. Each check leaves a line or two in the log of the
OpenVPN server, such as `TLS Error: cannot locate HMAC in incoming packet`.

## Update

`tools/deploy.sh <ssh-host>` installs this checkout and `ph4-monitlib` next to it on a host that already runs the service.
It makes a backup, waits until the Telegram bot starts and prints the rollback command.

An OS upgrade can leave the packages behind with the old Python, the service then restarts in a loop with
`ModuleNotFoundError`. The script repairs that: it moves the service to its own environment, `/opt/ph4connmon`.
On Debian and Ubuntu it needs `python3-venv`.

## Notification examples

```
Status: nas-ssh @ 127.0.0.1:3022 - ssh over ssh, open: True (0x), app: SSH-2.0-OpenSSH_8.2, 0.12s
nas-web @ 127.0.0.1:2001 - https over ssh, open: True (0x), app: True, 0.02s
rpi-ssh @ 127.0.0.1:1022 - ssh over ssh, open: True (0x), app: SSH-2.0-OpenSSH_8.2, 0.03s, 2.19 s old
```

A message is sent when a connection changes. It lists the state of all connections.
If email user is empty, email notifier is not use. Likewise, if bot API key is empty, telegram is not used.

## Usage

Send `/help` message to the Telegram bot

```
Help:
/start - register
/stop - deregister
/help - this list
/status - brief status
/full_status - full status
/log - log of latest events
/noemail - disable email reporting
/doemail - enable email reporting
/mute_email <time> - mute email notifications, e.g. for 30s, 10m, 2h or 1d
/unmute_email - unmute email notifications
/mute_tel <time> - mute telegram notifications
/unmute_tel - unmute telegram notifications
/restart - restart the monitor
```

If the bot cannot start, e.g., the network is not up yet, it keeps trying. Notifications from that time are not sent
later, use `/status` to see the current state.

## Dependencies
This project uses monitoring tool library https://github.com/ph4r05/ph4-monitlib

## Development

Install pre-commit hooks defined by `.pre-commit-config.yaml`

```shell
pip3 install -U pre-commit
pre-commit install
```

Auto fix
```shell
pre-commit run --all-files
```

Plugin version update
```shell
pre-commit autoupdate
```
