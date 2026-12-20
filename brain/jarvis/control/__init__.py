"""Control jobs: the worker sees the screen and uses the mouse and keyboard of this Mac.

- ``preflight``: the start-up checks (--allow-control, macOS, the three system tools, Screen Recording
  and Accessibility already granted, read without prompting) and the "control ON/OFF" log line.
- ``loop``: ControlWorker, Claude's computer use tool behind the worker's model seam, with every guard
  checked by the brain before each input action; ControlStopped and UserTookOver.
- ``guards``: the deny list of applications, the takeover distance and the limits of a job.
- ``driver``: the Driver protocol, the one seam to the screen, the mouse and the keyboard.
- ``macos``: MacDriver, the real driver (Quartz through ctypes; screencapture, sips and lsappinfo).
- ``geometry``: the mapping from screenshot pixels to screen points, and image sizes.
- ``keys``: key names, macOS key codes and the refused combinations.

Nothing here imports ``anthropic`` at import time, and nothing touches the screen or the input until a
job runs: importing the package loads no framework.
"""
