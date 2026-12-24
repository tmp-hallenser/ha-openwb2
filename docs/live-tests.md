# Tests with a real openWB

The automatic tests use only a simulated openWB. These here use your real one. They
never run by themselves, not in GitHub Actions either: you start them.

| Command | What it does | Effect on openWB |
|---|---|---|
| `make live-topics` | Are all topics there that the integration reads? | only reads |
| `make live-entities` | Would the entities show plausible values? | only reads |
| `make live-discovery` | Would your openWB be offered as a discovered device? | only reads, without a login |
| `make live-read` | The three above, one after the other | only reads |
| `make live-search AGREE=yes` | Does openWB answer to a search for updates? | searches once, installs nothing |
| `make live-write AGREE=yes` | Does openWB accept and confirm changes? | **changes settings** and puts them back |
| `make live-restore AGREE=yes` | Puts back what `live-write` could not | restores settings |

`AGREE=yes` means that the owner of the openWB knows what the test does and agrees.
Without it, the test refuses. **Read [live-write-test.md](live-write-test.md) before
`live-write`**; it also describes further options and what to do if something goes wrong.

Not covered: installing an update. Try that in Home Assistant, after a backup.

## Before the first test

1. Run `make setup` once.
2. Create the file for the login, which only you can read. A file that exists already
   keeps its content:

   ```sh
   (umask 077; mkdir -p ~/.config/ha-openwb2; touch ~/.config/ha-openwb2/openwb.env)
   ```

3. Open it in an editor and fill in the login of an openWB user. Do not type the
   password into a command or a chat.

   ```
   OPENWB_HOST=
   OPENWB_PORT=8883
   OPENWB_USERNAME=
   OPENWB_PASSWORD=
   ```

   The tests use the encrypted connection and need a login. A user with few rights
   sees fewer topics.

Delete the file when you no longer need it.

## Results

- `live-topics`: a missing topic is normal if you do not have such a device, for
  example a battery.
- `live-entities`: look for `NOT PLAUSIBLE`.
- `live-discovery`: "Offered" is right for an openWB. Other devices, such as a Dimm- &
  Control-Kit, must not be offered, even if their name begins with "openwb":

  ```sh
  make live-discovery DEVICE=<address>
  ```

  Whether Home Assistant notices the device in your network is not tested.

The output contains no address, name, serial number or login, so it can be passed on.
