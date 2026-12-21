# PC Controller for WiZ bulbs

Control a WiZ smart bulb from a Windows PC: color, white, scenes, music sync and
screen sync. Everything runs on your own network. No account, no cloud and no
extra Python packages.

**Unofficial.** This project is not made by, endorsed by or connected to WiZ or
Signify. "WiZ" is their trademark and is used here only to say which bulbs it
works with.

![The app window, with a glass bulb lit in the bulb's current color](docs/screenshot.jpg)

> **Flashing lights:** music sync and screen sync can make the bulb and the app
> window flash quickly. If you or anyone nearby is sensitive to flashing lights,
> do not use the "Beat colors" and "Bass / Mid / High" modes.

## What it does

- **On/off, brightness, any color, warm to cool white, and 30 built-in scenes**
- **Music sync** follows whatever the PC is playing. It learns the rhythm and sends
  the flash slightly early, to make up for the delay of Wi-Fi and the bulb.
- **Screen sync** gives the bulb the main color of a movie or game.
- **Keyboard shortcuts** that also work when the app is closed (off by default)
- **Several bulbs at once**: colors, sync and shortcuts go to every bulb you choose
- **Defaults** for the bulbs, the light and what happens when the app opens

## Requirements

- Windows 10 or 11
- [Python](https://www.python.org/downloads/) 3.11 or newer
- Microsoft Edge or Google Chrome, which shows the app window
- A WiZ bulb already set up with the WiZ phone app, on the same network as the PC.
  Color features need a color bulb.

In the WiZ phone app, **Allow local communication** must be on.

## Start

1. Download this project (**Code > Download ZIP**) and extract it.
2. Double-click `wiz.pyw`.

The first start searches your network for a few seconds and uses the first bulb it
finds.

**Several bulbs:** open **Settings > Bulbs** and click each bulb you want, or **Choose
all**. If one has no power, the others keep working. White-only bulbs follow on/off
and brightness when you pick a color.

To keep the app at hand, right-click its taskbar icon and choose **Pin to taskbar**.

## Keyboard shortcuts

Turn them on with the **Shortcuts** button. Click a shortcut to change it.

| Action | Default |
|---|---|
| On / off | `Ctrl+Alt+L` |
| Brighter | `Ctrl+Alt+PageUp` |
| Dimmer | `Ctrl+Alt+PageDown` |
| Default light | `Ctrl+Alt+K` |

This starts a small background process and adds it to your Windows startup
programs. Turning shortcuts off removes both.

## Command line

```
python wiz.pyw on | off | toggle | status
python wiz.pyw dim 40 | temp 2700 | color ff8800 | scene Cozy
python wiz.pyw default
python wiz.pyw music | screen
```

## Tips

- **Music flash late or early?** Move **Timing** while a song plays. Bluetooth
  speakers need a different value than wired ones.
- **Screen sync stays dark?** Protected video, such as Netflix, and some exclusive
  fullscreen games cannot be read. Run games in a borderless window.
- **Bulb not found?** Check its power, that the PC is on the same network, and that
  local communication is allowed. Guest networks often block devices from each other.
  The search covers networks like `192.168.1.x`, one block of 256 addresses.

## Privacy and safety

- The app talks only to bulbs on your local network, over UDP port 38899.
- Music sync listens to the PC's sound output, not the microphone. Screen sync reads a
  64x36 pixel copy of the screen. Neither is saved or sent anywhere; the bulb only
  receives colors.
- The window is a local web page. Its server accepts connections from this PC only and
  needs a random key that changes at every start.
- Your bulbs' addresses and preferences are kept in `settings.json`, which Git ignores.

## Files

| File | Purpose |
|---|---|
| `wiz.pyw` | The app, the command line and the bulb connection |
| `music.py` | Sound capture, beat detection and prediction |
| `screen.py` | Screen colors |
| `hotkeys.py` | Shortcuts that work everywhere |
| `taskbar.py` | The app's own name and icon on the taskbar |
| `ui/` | The window. The bulb and room pictures were made with an AI image generator. |

## License

[MIT](LICENSE)
