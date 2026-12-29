"""Sample aggregate RSS for a dedicated Jarvis replay and count process/child CPU."""
import json
import subprocess
import sys
import time

from tests.live.integrations_voice import OUT


def sample(pid):
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid=,rss="], text=True)
    children = {}
    rss = {}
    for line in rows.splitlines():
        child, parent, size = map(int, line.split())
        children.setdefault(parent, []).append(child)
        rss[child] = size
    pending = [pid]
    total = 0
    for item in pending:
        pending.extend(children.get(item, []))
        total += rss.get(item, 0)
    return total / 1024


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        return subprocess.call([sys.executable, "-m", "tests.live.workspace_voice", "--help"])
    tag = sys.argv[1]
    proc = subprocess.Popen([sys.executable, "-m", "tests.live.workspace_voice", *sys.argv[1:]])
    start = time.monotonic()
    samples = []
    try:
        while proc.poll() is None:
            samples.append(sample(proc.pid))
            time.sleep(.5)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()
    elapsed = time.monotonic() - start
    # CPU from the benchmark itself is emitted by workspace_voice, excluding this sampler.
    if proc.returncode == 0 and samples:
        output = dict(elapsed_s=elapsed, peak_mib=max(samples), mean_mib=sum(samples)/len(samples), rss_mib=samples)
        (OUT / f"resources-{tag}.json").write_text(json.dumps(output))
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
