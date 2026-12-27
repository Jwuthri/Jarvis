"""Control jobs: the worker sees the screen and uses the mouse and keyboard of this Mac.

- ``preflight``: the start-up checks (--allow-control, macOS, the three system tools, Screen Recording
  already granted and, in background and drive mode, Accessibility, read without prompting) and the
  "control ON/OFF" log line, which names the mode.
- ``dry_run``: the three modes (dry-run, the default, background and drive) and DryRunDriver, which reads
  the screen through the read side of the real driver alone and posts no input event.
- ``loop``: ControlWorker, Claude's computer use tool behind the worker's model seam, with every guard
  checked by the brain before each input action; ControlStopped and UserTookOver.
- ``guards``: the deny list of applications, the takeover distance and the limits of a job.
- ``driver``: the ScreenReader and Driver protocols, the one seam to the screen, the mouse and the keyboard.
- ``macos``: MacScreen and MacDriver use Quartz and lsappinfo. ``native_capture`` uses ScreenCaptureKit
  for in-memory JPEGs with screencapture and sips as the fallback.
- ``macos_background``: MacBackgroundDriver, the driver of background mode: one target app, its own window
  and Jarvis's own cursor. ``target``: that app; ``apps``: installed apps found by name.
- ``macos_watch``: MacWatchDriver, the driver of drive mode: input goes to the app in front's process while
  the user watches; the real pointer is borrowed for one action, then put back, only where it must be.
- ``geometry``: the mapping from screenshot pixels to screen points, and image sizes.
- ``keys``: key names, macOS key codes and the refused combinations.

Nothing here imports ``anthropic`` at import time, and nothing touches the screen or the input until a
job runs: importing the package loads no framework.
"""
