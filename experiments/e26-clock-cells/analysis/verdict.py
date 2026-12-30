"""E26 SPEC §4.1's reading across a rung's seeds, the N_max range, the run chain's next action, and §6.1's age check.
Stdlib only.

  python3 verdict.py next  PART ARM OUT_DIR [--start N] [--tag TAG] LADDER...
      -> the chain's next action as one JSON line: {"do": "rung"|"seed"|"rerun"|"stop"|"halt", "n", "seed"}
         ("rerun" adds "warmup_x": 2; "stop" and "halt" add "why")
  python3 verdict.py range PART ARM OUT_DIR [--start N] [--tag TAG] LADDER...
      -> ladder_range of the rungs' readings as one JSON line: {"lo", "hi", "labelled"}
  Exit 3 on a rig error (E24's RigError: a verdict file carrying a rig error, the resident guard among them, a
  missing input, seeds judged on different baselines, an age check that cannot be read), the reason on stderr.

OUT_DIR is the arm's run dir (E15's runs/<point>/<arm>); a rung's seed dirs are N<n>[-TAG][-w2][-s<seed>], seed 1
without the -s part (E24's chain.sh: tag s<seed> for every seed but 1), -w2 the age check's re-run at double the
warm-up. Only dirs with a record.json, at a ladder rung and of the part's seeds (seeds_for) are read.

Seeds (SPEC §4.1): T runs seeds 7, 8, 9 at every rung of its ladder, the ladder's last rung only when the one below
it does not read fail (§6.5: 320 and 1280). The other parts climb on seed 1 from the start rung; a within-noise rung
gets seeds 2 and 3 before the climb goes on; at the first fail, or at the ladder's top, the highest hold below it
(the range's bottom) gets seeds 2 and 3, after which the next action is computed again on the new reading. A start
rung that fails with no hold below it steps down one rung, seed 1 (E24's chainlib.plan, E16's step-down rule), unless
it is the ladder's first. An unread rung (no long call, a call without trace) halts.

Age check (SPEC §6.1, in place of E24's footprint-drift repeat for warm-ups of 3600 s and more): on an e24-resident
rung with params.json's warmup_s >= AGE_MIN_WARMUP_S, the median live-VM age in each third of the window must change
by less than AGE_MAX_CHANGE from the first third to the last. An invalid seed run is re-run once at double the warm-up
(-w2), which then counts in its place if its own check passes; a second failure halts.
"""
import argparse
import json
import os
import re
import statistics
import sys

from _e24 import judge, results_tables
from cluster import cluster_reading

RigError = judge.RigError
HOLD, FAIL, NOISE = results_tables.HOLD, results_tables.FAIL, results_tables.NOISE
UNREAD = "unread"
SEEDS = {"T": [7, 8, 9]}  # SPEC §6.5
DEFAULT_SEEDS = [1, 2, 3]
MAX_SEEDS = 3
AGE_ARMS = ("e24-resident",)  # SPEC §6.1: "each resident rung"
AGE_MIN_WARMUP_S = 3600  # SPEC §6: the age check replaces the drift repeat for 3600 s and 7200 s warm-ups
AGE_MAX_CHANGE = 0.10  # valid when the median age changes by less than this, first third to last
RERUN_TAG = "w2"
WARMUP_X = 2
EXIT_RIG_ERROR = 3


def seeds_for(part):
    """The part's seed list, in the order they are run."""
    return list(SEEDS.get(part, DEFAULT_SEEDS))


# --- one rung's reading over its seeds -----------------------------------------------------------------------------

def _seed_of(d):
    """params.json's seed, else the dir name's -s<seed>, else 1."""
    try:
        s = judge._read_json(os.path.join(d, "params.json")).get("seed")
    except RigError:
        s = None
    if isinstance(s, int) and not isinstance(s, bool):
        return s
    m = re.search(r"-s(\d+)$", os.path.basename(os.path.normpath(d)))
    return int(m.group(1)) if m else 1


def _baseline_key(b):
    return b.get("global_median_ms"), b.get("class_medians") or {}


def rung_reading(rung_dirs):
    """SPEC §4.1 on one rung's counted seed dirs: {"reading": hold|within noise|fail|unread, "seeds": [seed, ...],
    "cluster": cluster.cluster_reading or None, "nontail_fail_seeds": [seed, ...], "nontail": {seed: [rule, ...]}}.
    A seed fails a non-tail rule when E24's verdict (e24-verdict.json, rule.judge_rule's rules) has one of
    results_tables.NONTAIL_RULES False; when most seeds do, the rung reads fail whatever the interval says. RigError
    when a verdict file is missing or carries a rig error (the resident guard's among them), an input is missing, two
    dirs are the same seed, or the seeds were judged on different N = 1 baselines."""
    seed_calls, nontail, base = {}, {}, None
    for d in rung_dirs:
        seed = _seed_of(d)
        if seed in seed_calls:
            raise RigError("%s: seed %d counted twice" % (d, seed))
        v = judge._read_json(os.path.join(d, judge.VERDICT))
        if v.get("rig_error"):
            raise RigError("%s: %s" % (d, v["rig_error"]))
        if (v.get("guard") or {}).get("ok") is False:
            raise RigError("%s: resident guard tripped" % d)
        params = judge._read_json(os.path.join(d, "params.json"))
        b = judge._read_json(judge._baseline_path(d, params))
        if base is None:
            base = b
        elif _baseline_key(b) != _baseline_key(base):
            raise RigError("%s: seeds judged on different N = 1 baselines" % d)
        seed_calls[seed] = judge._read_jsonl(os.path.join(d, "calls.jsonl"))
        try:
            nontail[seed] = results_tables.seed_nontail_fails(d)
        except (KeyError, TypeError) as e:
            raise RigError("%s: %s has no rule %s" % (d, judge.VERDICT, e))
    seeds = sorted(seed_calls)
    cluster = cluster_reading(seed_calls, base) if seeds else None
    fails = [s for s in seeds if nontail[s]]
    reading = cluster["reading"] if cluster else UNREAD
    if seeds and 2 * len(fails) > len(seeds):
        reading = FAIL
    return {"reading": reading, "seeds": seeds, "cluster": cluster, "nontail_fail_seeds": fails, "nontail": nontail}


# --- the range -------------------------------------------------------------------------------------------------------

def ladder_range(readings):
    """SPEC §4.1's N_max range from {N: reading}: walking up, "hi" the highest rung that is not fail and "lo" the
    highest hold, both below the first fail, which is "labelled"; an unread rung (any other reading) ends the walk
    with labelled None, as does the ladder's top."""
    lo = hi = None
    for n in sorted(readings):
        v = readings[n]
        if v == FAIL:
            return {"lo": lo, "hi": hi, "labelled": n}
        if v not in (HOLD, NOISE):
            break
        hi = n
        if v == HOLD:
            lo = n
    return {"lo": lo, "hi": hi, "labelled": None}


# --- the next action -------------------------------------------------------------------------------------------------

def _stop(why):
    return {"do": "stop", "n": None, "seed": None, "why": why}


def _halt(n, seed, why):
    return {"do": "halt", "n": n, "seed": seed, "why": why}


def _more(n, got, seeds):
    """The next of seeds not yet run at rung n: "rung" when none is, else "seed"; None when all are."""
    run = set((got or {}).get("seeds") or ())
    left = [s for s in seeds if s not in run]
    if not left:
        return None
    return {"do": "seed" if run else "rung", "n": n, "seed": left[0]}


def _age_action(readings):
    """A re-run or a halt for the lowest rung whose seed's last age check failed, else None."""
    for n in sorted(readings):
        for s, checks in sorted((readings[n].get("age") or {}).items()):
            if checks and checks[-1] is False:
                if len(checks) >= 2:
                    return _halt(n, s, "age check failed twice")
                return {"do": "rerun", "n": n, "seed": s, "warmup_x": WARMUP_X}
    return None


def _next_t(readings, ladder, i0, seeds):
    for i in range(i0, len(ladder)):
        n = ladder[i]
        if i == len(ladder) - 1 and i > i0 and (readings.get(ladder[i - 1]) or {}).get("reading") == FAIL:
            return _stop("%d reads fail: the last rung %d is not run" % (ladder[i - 1], n))
        got = readings.get(n)
        nx = _more(n, got, seeds)
        if nx:
            return nx
        if got["reading"] not in (HOLD, NOISE, FAIL):
            return _halt(n, None, "rung reads %s" % got["reading"])
    return _stop("every rung run on seeds %s" % seeds)


def next_action(readings, ladder, start, part=None):
    """The chain's next run for one part x arm. readings: {N: {"reading", "seeds": [counted seed, ...], "age":
    {seed: [valid, ...] per run, the -w2 re-run last]}}; ladder: the part's rungs; start: the start rung.
    {"do": "rung" (a rung's first seed), "seed" (another seed at a rung run), "rerun" (the same seed at warmup_x
    times the warm-up), "stop" or "halt", "n", "seed"}: see the module docstring."""
    age = _age_action(readings)
    if age:
        return age
    seeds = seeds_for(part)
    lo = min([ladder.index(n) for n in readings if n in ladder and readings[n].get("seeds")] + [ladder.index(start)])
    if part == "T":
        return _next_t(readings, ladder, lo, seeds)
    bottom = None
    for i in range(lo, len(ladder)):
        n = ladder[i]
        got = readings.get(n)
        if not got or not got.get("seeds"):
            return _more(n, None, seeds)
        v = got["reading"]
        if v == NOISE:
            if len(got["seeds"]) < MAX_SEEDS:
                return _more(n, got, seeds)
        elif v == HOLD:
            bottom = n
        elif v == FAIL:
            if bottom is None and i > 0 and i == lo:
                return _more(ladder[i - 1], None, seeds)
            break
        else:
            return _halt(n, None, "rung reads %s" % v)
    if bottom is not None and len(readings[bottom]["seeds"]) < MAX_SEEDS:
        return _more(bottom, readings[bottom], seeds)
    return _stop("decided")


# --- the age check (SPEC §6.1) -----------------------------------------------------------------------------------------

def age_valid(medians):
    """True when the last third's median age is within AGE_MAX_CHANGE of the first's (either way)."""
    first, last = medians[0], medians[-1]
    return first > 0 and abs(last - first) < AGE_MAX_CHANGE * first


def _not_read(why):
    return {"valid": None, "median_age_s": None, "reason": why}


def age_check(rung_dir):
    """{"valid": bool, "median_age_s": [first, middle, last third]}: per third of the window (params.json's warmup_s
    and window_s, on the samples' t), the median over every window sample of every live VM's age (the sample's ts less
    the VM's restore), the VMs and their samples from E24's VM identity (results_tables.identity: E17's
    vm_age_lease.mapping for the lease-mode arms, E16's replay for e24-sbx). {"valid": None, "median_age_s": None,
    "reason"} when it cannot be read: no params, no worker.log or samples, a mapping that is not valid, or a third
    with no live VM."""
    try:
        params = judge._read_json(os.path.join(rung_dir, "params.json"))
        lo, win = float(params["warmup_s"]), float(params["window_s"])
    except (RigError, KeyError, TypeError, ValueError) as e:
        return _not_read("params.json: %s" % e)
    m = results_tables.identity(rung_dir, params.get("arm"))
    if m.get("error"):
        return _not_read("VM identity: %s" % m["error"])
    if m["reasons"]:
        return _not_read("VM mapping not valid: %s" % "; ".join(m["reasons"]))
    t_of = {s["ts"]: s["t"] for s in m["samples"] if s.get("ts") is not None and s.get("t") is not None}
    thirds = [[], [], []]
    for vid, series in m["obs_all"].items():
        for ts, _ in series:
            t = t_of.get(ts)
            if t is None or not lo <= t <= lo + win:
                continue
            thirds[min(2, int((t - lo) * 3 // win))].append(ts - m["born"][vid])
    if not all(thirds):
        return _not_read("a third of the window has no live-VM sample")
    med = [statistics.median(x) for x in thirds]
    return {"valid": age_valid(med), "median_age_s": med}


# --- the CLI ------------------------------------------------------------------------------------------------------------

def _dir_re(tag):
    return re.compile(r"^N(\d+)%s(-%s)?(?:-s(\d+))?$" % ("-" + re.escape(tag) if tag else "", RERUN_TAG))


def seed_runs(out_dir, ladder, seeds, tag=None):
    """{N: {seed: [first run's dir, the -w2 re-run's dir]}} (each when present) of OUT_DIR's complete rung dirs (with a
    record.json) at the ladder's rungs and of the given seeds."""
    rx, out = _dir_re(tag), {}
    for name in sorted(os.listdir(out_dir)):
        m = rx.match(name)
        d = os.path.join(out_dir, name)
        if not m or not os.path.isfile(os.path.join(d, "record.json")):
            continue
        n, rerun, seed = int(m.group(1)), bool(m.group(2)), int(m.group(3) or 1)
        if n not in ladder or seed not in seeds:
            continue
        runs = out.setdefault(n, {}).setdefault(seed, [None, None])
        runs[1 if rerun else 0] = d
    return {n: {s: [d for d in r if d] for s, r in by.items()} for n, by in out.items()}


def _needs_age(d, arm):
    if arm not in AGE_ARMS:
        return False
    w = judge._read_json(os.path.join(d, "params.json")).get("warmup_s")
    return isinstance(w, (int, float)) and w >= AGE_MIN_WARMUP_S


def collect(part, arm, out_dir, ladder, tag=None):
    """{N: rung_reading + "age": {seed: [valid, ...]}} for every ladder rung OUT_DIR has a run of. A seed's counted
    run is its last one whose age check passed or was not needed; a seed whose last run failed it is not counted.
    RigError when an age check cannot be read."""
    out = {}
    for n, by in sorted(seed_runs(out_dir, ladder, seeds_for(part), tag).items()):
        counted, age = [], {}
        for s, runs in sorted(by.items()):
            use = None
            for d in runs:
                if _needs_age(d, arm):
                    a = age_check(d)
                    if a["valid"] is None:
                        raise RigError("%s: age check: %s" % (d, a["reason"]))
                    age.setdefault(s, []).append(a["valid"])
                    use = d if a["valid"] else None
                else:
                    use = d
            if use:
                counted.append(use)
        rd = rung_reading(counted) if counted else {"reading": None, "seeds": []}
        rd["age"] = age
        out[n] = rd
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="E26 SPEC §4.1: the chain's next action, or the N_max range")
    ap.add_argument("cmd", choices=("next", "range"))
    ap.add_argument("part")
    ap.add_argument("arm")
    ap.add_argument("out_dir")
    ap.add_argument("ladder", nargs="+", type=int)
    ap.add_argument("--start", type=int, help="the start rung (default: the ladder's first)")
    ap.add_argument("--tag", help="the rung dirs' tag prefix (N<n>-TAG...)")
    a = ap.parse_intermixed_args(argv)
    start = a.ladder[0] if a.start is None else a.start
    if start not in a.ladder:
        print("verdict.py: start %d is not on the ladder" % start, file=sys.stderr)
        return 2
    try:
        readings = collect(a.part, a.arm, a.out_dir, a.ladder, a.tag)
    except (RigError, OSError) as e:
        print("verdict.py: rig error: %s" % e, file=sys.stderr)
        return EXIT_RIG_ERROR
    if a.cmd == "next":
        out = next_action(readings, a.ladder, start, a.part)
    else:
        out = ladder_range({n: r["reading"] for n, r in readings.items() if r["seeds"]})
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
