"""Shared pricing logic used by the order flow."""


def apply_discount(amount, rate):
    return amount * (1 - rate)


def calculate_total(prices):
    return apply_discount(sum(prices), 0.1)
