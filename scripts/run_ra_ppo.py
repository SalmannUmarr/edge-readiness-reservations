#!/usr/bin/env python3
"""Train masked PPO on synthetic traces and evaluate on held-out seeds."""

import argparse
import csv
from dataclasses import replace
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from readiness_reservations.ra_ppo import ACTIONS, Policy, rollout
from readiness_reservations.simulator import Config, POLICIES, simulate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--episodes", type=int, default=192)
    parser.add_argument("--tasks", type=int, default=1000)
    parser.add_argument("--seeds", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", type=Path, default=ROOT / "results_ra_ppo")
    args = parser.parse_args()
    if min(args.episodes, args.tasks, args.seeds) < 1:
        parser.error("episodes, tasks and seeds must be positive")
    if not 0 <= args.seed < 2**32:
        parser.error("seed must be an unsigned 32-bit integer")

    configs = [
        Config(tasks=args.tasks, dispatch_delay_ms=d, eviction_rate_per_s=e,
               competing_load=l, reservation_ttl_ms=t)
        for d in (10.0, 30.0) for e in (2.0, 8.0) for l in (0.35, 0.75)
        for t in (20.0, 50.0, 100.0)
    ]
    # TTL is picked at each decision, so train on the eight workload regimes.
    training = [c for c in configs if c.reservation_ttl_ms == 50.0]
    policy = Policy(args.seed)
    batch = []
    for episode in range(args.episodes):
        cfg = training[episode % len(training)]
        batch.append(rollout(policy, cfg, 1000000 + episode, train=True))
        if len(batch) == 8 or episode + 1 == args.episodes:
            policy.update(*(np.concatenate(values) for values in zip(*batch)))
            batch.clear()

    rows = []
    action_counts = [0] * len(ACTIONS)
    paired = {name: [] for name in POLICIES}
    for seed in range(10001, 10001 + args.seeds):
        differences = {name: [] for name in POLICIES}
        for cfg in training:
            learned = rollout(policy, cfg, seed, train=False, action_counts=action_counts).row(cfg)
            learned["reservation_ttl_ms"] = "learned"
            rows.append(learned)
            for name in POLICIES:
                for lifetime in ((20.0, 50.0, 100.0) if name in
                                 ("artifact_only", "slot_only", "joint_reservation") else (50.0,)):
                    fixed = simulate(name, replace(cfg, reservation_ttl_ms=lifetime), seed).row(
                        replace(cfg, reservation_ttl_ms=lifetime))
                    rows.append(fixed)
                    if lifetime == 50.0:
                        differences[name].append(learned["deadline_satisfaction"] - fixed["deadline_satisfaction"])
        for name, values in differences.items():
            paired[name].append(float(np.mean(values)))

    bootstrap = np.random.default_rng(args.seed + 1)
    indices = bootstrap.integers(args.seeds, size=(5000, args.seeds))
    contrasts = {}
    for name, values in paired.items():
        sample = np.asarray(values)
        interval = np.percentile(sample[indices].mean(axis=1) * 100, [2.5, 97.5])
        contrasts[name] = dict(mean_pp=float(sample.mean() * 100), ci95_pp=interval.tolist())
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "held_out_runs.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    np.savez(args.output / "policy.npz", **policy.params)
    summary = {
        "model_seed": args.seed, "training_episodes": args.episodes,
        "training_seed_range": [1000000, 999999 + args.episodes],
        "evaluation_seed_range": [10001, 10000 + args.seeds],
        "tasks_per_episode": args.tasks, "actions": ACTIONS,
        "ra_ppo_deadline_satisfaction": float(np.mean([
            row["deadline_satisfaction"] for row in rows if row["policy"] == "ra_ppo"
        ])),
        "evaluation_action_counts": dict(zip(
            ("cloud", "edge_no_hold", "joint_20ms", "joint_50ms", "joint_100ms"), action_counts)),
        "paired_difference_vs_baselines_at_50ms": contrasts,
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
