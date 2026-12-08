"""Masked, clipped PPO for worker selection and reservation duration."""

from __future__ import annotations

import numpy as np

from .simulator import Config, Metrics, simulate

# Cloud, unreserved edge, then joint reservation with a candidate duration.
ACTIONS = ((False, 0.0), (True, 0.0), (True, 20.0), (True, 50.0), (True, 100.0))
OBSERVATION_SIZE = 11


class Policy:
    def __init__(self, seed: int, hidden: int = 32):
        self.rng = np.random.default_rng(seed)
        self.params = {
            "input": self.rng.normal(0, 0.2, (OBSERVATION_SIZE, hidden)),
            "hidden_bias": np.zeros(hidden),
            "actor": self.rng.normal(0, 0.02, (hidden, len(ACTIONS))),
            "actor_bias": np.zeros(len(ACTIONS)),
            "critic": self.rng.normal(0, 0.02, hidden),
            "critic_bias": np.zeros(1),
        }
        self.first = {k: np.zeros_like(v) for k, v in self.params.items()}
        self.second = {k: np.zeros_like(v) for k, v in self.params.items()}
        self.updates = 0

    def forward(self, observations, edge_allowed):
        p = self.params
        hidden = np.tanh(observations @ p["input"] + p["hidden_bias"])
        logits = hidden @ p["actor"] + p["actor_bias"]
        logits[~edge_allowed, 1:] = -np.inf
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        return hidden, exp / exp.sum(axis=1, keepdims=True), hidden @ p["critic"] + p["critic_bias"]

    def update(self, observations, allowed, actions, old_log_prob, advantages, returns,
               *, epochs=5, batch_size=128, learning_rate=0.001, clip=0.2):
        advantages = (advantages - advantages.mean()) / (advantages.std() + 1e-8)
        for _ in range(epochs):
            order = self.rng.permutation(len(actions))
            for start in range(0, len(order), batch_size):
                i = order[start:start + batch_size]
                x, action = observations[i], actions[i]
                hidden, prob, value = self.forward(x, allowed[i])
                rows = np.arange(len(i))
                ratio = np.exp(np.log(prob[rows, action]) - old_log_prob[i])
                adv = advantages[i]
                clipped = ((adv > 0) & (ratio > 1 + clip)) | ((adv < 0) & (ratio < 1 - clip))

                # Derivative of the negative clipped PPO surrogate and half-MSE value loss.
                dlogits = -prob.copy()
                dlogits[rows, action] += 1
                dlogits *= np.where(clipped, 0, -adv * ratio)[:, None] / len(i)
                dvalue = (value - returns[i]) * (0.5 / len(i))
                dhidden = (dlogits @ self.params["actor"].T
                           + dvalue[:, None] * self.params["critic"]) * (1 - hidden ** 2)
                self.adam({
                    "input": x.T @ dhidden,
                    "hidden_bias": dhidden.sum(axis=0),
                    "actor": hidden.T @ dlogits,
                    "actor_bias": dlogits.sum(axis=0),
                    "critic": hidden.T @ dvalue,
                    "critic_bias": np.array([dvalue.sum()]),
                }, learning_rate)

    def adam(self, gradients, learning_rate):
        self.updates += 1
        norm = np.sqrt(sum(np.sum(g ** 2) for g in gradients.values()))
        for key, grad in gradients.items():
            grad = grad * min(1.0, 0.5 / max(norm, 1e-12))
            m = self.first[key] = 0.9 * self.first[key] + 0.1 * grad
            v = self.second[key] = 0.999 * self.second[key] + 0.001 * grad ** 2
            self.params[key] -= learning_rate * (m / (1 - 0.9 ** self.updates)) / (
                np.sqrt(v / (1 - 0.999 ** self.updates)) + 1e-8
            )


def cumulative_reward(metrics: Metrics, cfg: Config) -> float:
    # +1 for on time, -1 for missed (the per-task constant is subtracted in rollout).
    return (2 * metrics.deadlines_met - 0.25 * metrics.readiness_refusals
            - 0.10 * metrics.cloud_fallbacks - 0.01 * metrics.control_messages
            - 0.001 * metrics.unused_reserved_slot_ms
            - 0.001 * metrics.pinned_mb_ms / cfg.artifact_size_mb
            - 10 * metrics.invalid_version_executions)


def rollout(policy: Policy, cfg: Config, seed: int, *, train: bool, action_counts=None):
    observations, masks, actions, log_prob, values, rewards = [], [], [], [], [], []
    previous = 0.0

    def decide(obs, allowed, metrics):
        nonlocal previous
        _, prob, value = policy.forward(np.asarray([obs]), np.array([allowed]))
        action = (policy.rng.choice(len(ACTIONS), p=prob[0]) if train else int(prob[0].argmax()))
        if action_counts is not None:
            action_counts[action] += 1
        if train:
            current = cumulative_reward(metrics, cfg)
            if actions:
                rewards.append(current - previous - 1.0)
            previous = current if actions else 0.0
            observations.append(obs)
            masks.append(allowed)
            actions.append(action)
            log_prob.append(np.log(prob[0, action]))
            values.append(value[0])
        return ACTIONS[action]

    metrics = simulate("ra_ppo", cfg, seed, decide=decide)
    if not train:
        return metrics

    rewards.append(cumulative_reward(metrics, cfg) - previous - 1.0)
    advantages = np.empty(len(rewards))
    next_value, gae = 0.0, 0.0
    for i in reversed(range(len(rewards))):
        delta = rewards[i] + 0.99 * next_value - values[i]
        gae = delta + 0.99 * 0.95 * gae
        advantages[i] = gae
        next_value = values[i]
    return tuple(map(np.asarray, (observations, masks, actions, log_prob, advantages,
                                 advantages + np.asarray(values))))
