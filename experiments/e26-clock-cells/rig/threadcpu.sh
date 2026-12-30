#!/usr/bin/env bash
# experiments/e26-clock-cells/rig/threadcpu.sh start OUT -- per-thread CPU of the VM processes (SPEC §9), for the
# CPU-tax split into guest (the vCPU threads) and VMM. Read-only.
#
# Every 60 s until SIGTERM (the first tick at once), 32 VM processes chosen at random afresh (all of them when fewer):
# the processes of E24_PROC whose comm is "firecracker". Per process its start time and, per thread
# (task/*/stat), comm, utime, stime and guest_time, in clock ticks. Firecracker names its vCPU threads "fc_vcpu <index>"
# (vstate/vcpu.rs); the other threads (the "firecracker" main thread, "fc_api", ...) are the VMM. One JSON line per tick
# in OUT/threadcpu.jsonl (created empty at start):
#   {"ts", "clk_tck", "vm_procs": VM processes found, "vms": [{"pid", "start", "threads": [{"tid", "comm", "utime",
#    "stime", "guest_time"}]}], "sampler": {"self_s", "children_s"}}
# sampler is this script's own CPU so far (bash's `times`: the shell and its reaped children, the per-tick python), in
# seconds, cumulative. A process or thread that ends mid-read is left out of that tick.
# A tick with no VM process (the e26-host arm runs none) writes no line: the file stays empty, and OUT/threadcpu.note
# says so at the first such tick. On SIGTERM a last note line: "ticks N, without a VM M, sampler CPU S s". Exit 0.
#
# Exit: 0; 2 usage. Test hooks: E24_PROC (default /proc), E26_SLEEP (default sleep: the period's timer).
set -uo pipefail
PROC=${E24_PROC:-/proc}
SLEEP=${E26_SLEEP:-sleep}
PERIOD=60 # timing: SPEC §9's sampling period, one tick a minute
NVM=32
[ $# -eq 2 ] && [ "$1" = start ] || {
  echo "usage: threadcpu.sh start OUT" >&2
  exit 2
}
OUT=$2
mkdir -p "$OUT" || exit 2
: >"$OUT/threadcpu.jsonl"
CLK=$(getconf CLK_TCK 2>/dev/null || echo 100)
note() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$OUT/threadcpu.note"; }
# cpu_s: this shell's and its children's CPU so far, "SELF CHILDREN" in seconds (bash's times: "XmY.YYYs XmY.YYYs")
cpu_s() {
  times | awk '{ s = 0; for (i = 1; i <= 2; i++) { split($i, a, "m"); sub("s", "", a[2]); s += a[1] * 60 + a[2] }
    printf "%s%.3f", (NR > 1 ? " " : ""), s }'
}

term=0
spid=""
trap 'term=1; [ -z "$spid" ] || kill "$spid" 2>/dev/null' TERM
ticks=0
empty=0
while [ "$term" = 0 ]; do
  ticks=$((ticks + 1))
  rc=0
  python3 - "$PROC" "$OUT/threadcpu.jsonl" "$NVM" "$CLK" "$(cpu_s)" <<'PY' || rc=$?
import json, os, random, sys, time
proc, out, nvm, clk, cpu = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5].split()


def read(path):
    with open(path) as f:
        return f.read()


def fields(stat):
    # after the comm's closing paren: field 3 (state) is index 0, so field k is index k - 3
    return stat[stat.rindex(")") + 2:].split()


vms = []
for p in os.listdir(proc):
    if p.isdigit():
        try:
            if read(os.path.join(proc, p, "comm")).strip() == "firecracker":
                vms.append(int(p))
        except OSError:
            pass
if not vms:
    sys.exit(3)
rows = []
for pid in sorted(random.sample(vms, min(nvm, len(vms)))):
    try:
        start = int(fields(read(os.path.join(proc, str(pid), "stat")))[19])
        tids = sorted(int(t) for t in os.listdir(os.path.join(proc, str(pid), "task")) if t.isdigit())
    except (OSError, ValueError, IndexError):
        continue
    threads = []
    for tid in tids:
        d = os.path.join(proc, str(pid), "task", str(tid))
        try:
            st = read(os.path.join(d, "stat"))
            f = fields(st)
            try:
                comm = read(os.path.join(d, "comm")).rstrip("\n")
            except OSError:
                comm = st[st.index("(") + 1:st.rindex(")")]
            threads.append({"tid": tid, "comm": comm, "utime": int(f[11]), "stime": int(f[12]),
                            "guest_time": int(f[40]) if len(f) > 40 else None})
        except (OSError, ValueError, IndexError):
            continue
    rows.append({"pid": pid, "start": start, "threads": threads})
line = {"ts": time.time(), "clk_tck": clk, "vm_procs": len(vms), "vms": rows,
        "sampler": {"self_s": float(cpu[0]), "children_s": float(cpu[1])}}
with open(out, "a") as fh:
    fh.write(json.dumps(line, sort_keys=True) + "\n")
PY
  if [ "$rc" = 3 ]; then
    empty=$((empty + 1))
    [ "$empty" != 1 ] || note "no VM process (comm firecracker) in $PROC: a tick without a VM writes no line"
  elif [ "$rc" != 0 ]; then
    note "tick $ticks: the sample failed (python exit $rc)"
  fi
  [ "$term" = 0 ] || break
  $SLEEP "$PERIOD" & # timing: the 60 s sampling period
  spid=$!
  wait "$spid"
  spid=""
done
read -r self children <<<"$(cpu_s)"
note "ticks $ticks, without a VM $empty, sampler CPU $(awk -v a="$self" -v b="$children" 'BEGIN { printf "%.3f", a + b }') s"
exit 0
