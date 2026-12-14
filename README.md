# Auto Clicker

A small Windows tool for repeating mouse clicks and keyboard presses. The included standalone build is for 64-bit Windows. The interface opens in English and also supports Italian, Spanish, French, German, Portuguese, Simplified Chinese, Japanese, Russian, and Hindi.

## Quick start

1. Open `Auto Clicker.exe`.
2. Choose **Mouse** or **Keyboard**. For keyboard input, click **Set key** and press the key you want to repeat.
3. Choose an action. For **Repeat presses**, set the interval in milliseconds; it starts at 100 ms.
4. Press **F6** to start, then press it again to stop. F6 is the default hotkey, and the status bar shows which key to press.

## Repeat options

- **Compact mode:** use the switch beside the status bar to reduce the window to the repeat target, mouse button or keyboard key, action, interval, and hotkey. In the compact window, the switch sits beside the hotkey controls. Turn it off to return to the full interface; the full-mode sequence and fixed-position switches are restored.
- **Repeat presses:** sends a brief press at the chosen interval, from 1 to 3,600,000 ms. Turn on **Variable** beside the interval to enter a minimum and maximum in that same range; the maximum must be at least the minimum. The app picks a new random whole number in that inclusive range after each press. The first time you enable it, both fields copy the current interval. Windows and the foreground app can affect the actual timing.
- **Hold down:** keeps the selected mouse button or key pressed until you stop the repeater, close the window, or its optional duration limit is reached.
- **Initial delay (ms):** waits before the first input. It defaults to 0; enter a whole number from 0 to 3,600,000. Press the hotkey during the countdown to cancel.
- **Limit run:** optional and off by default; its mode and value controls appear when enabled. Choose a number of presses (single repeater) or complete sequence cycles, or set a maximum duration in milliseconds. Duration limits also work with **Hold down**; count limits are unavailable there because a held input has no repeated presses.
- **Choose position:** turn the switch on, click **Pick position**, then click a point on screen. Its coordinates appear in the window, and mouse clicks use that fixed point. Press **Esc** to cancel; the selection click is intercepted so it does not reach the app underneath.
- **Sequence:** turn the switch on and open **Edit sequence** to combine mouse clicks and keyboard presses. The first time you enable it, the list gets one step matching the current target. Add, remove, and reorder steps; each has its own hold duration and pause after release, from 0 to 3,600,000 ms. Turn on **Variable** for a step to set its minimum and maximum pause; the maximum must be at least the minimum, and a new random whole number is chosen each time that step runs. A hold of 0 ms is a tap, and a new step starts with a fixed 100 ms pause. Each mouse step can follow the cursor or use its own picked screen position. Use **Export** and **Import** in the sequence editor to save or load a sequence as a versioned JSON file. Invalid or unsupported files are rejected without replacing the current sequence. The sequence repeats until you press the hotkey; if a run limit is enabled, it stops when the selected cycle count or duration is reached.

## Hotkey and stopping

F6 starts and stops repetition. To change it, click **Set hotkey** and press a single key within 10 seconds. **Esc** cancels key capture. Modifier keys by themselves (Ctrl, Alt, Shift, or Windows) cannot be assigned.

Closing the window stops repetition and releases any mouse button or key the app is holding. Settings are not saved, so each launch starts with the defaults.

## Privacy

Auto Clicker does not use the network. A Windows global keyboard hook checks key events in memory so the app can detect the hotkey, capture a selected key, and ignore auto-repeat while a key is held. It does not record, save, or send those events. Position selection briefly intercepts one physical mouse click to read its screen coordinates. Clicks and key presses are sent through Windows input APIs.

## Troubleshooting

- If the hotkey does not work in an app, choose a different key in case the app already uses it.
- If Windows blocks input to an app running as administrator, run Auto Clicker at the same permission level.
- To stop a running repeater, press its configured hotkey or close the window.

## Run from source

Requires Windows, Python 3.10 or later, and Tkinter:

```powershell
python AutoClicker.py
```

## Build the standalone EXE

The included EXE is for 64-bit Windows. To rebuild it, use Windows with Python 3.10 or later and PyInstaller. From the project folder, run:

```powershell
python -m pip install pyinstaller
python -m PyInstaller --clean --noconfirm --onefile --noconsole --name "Auto Clicker" --icon icon.ico AutoClicker.py
```

PyInstaller creates the rebuilt EXE in `dist`. The included `icon.ico` is embedded in the EXE; `icon.png` is the original image. The standalone EXE includes Python, so Python does not need to be installed on the computer where it runs.

## Screenshots

### Main window

![Main window](screenshots/screenshot1.png)

### Compact mode

![Compact mode](screenshots/screenshot2.png)

### Sequence editor

![Sequence editor](screenshots/screenshot3.png)

