from pricing import calculate_total


def checkout(prices):
    return {"total": calculate_total(prices)}
