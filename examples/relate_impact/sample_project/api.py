from orders import checkout


def handle_order(request):
    return checkout(request["prices"])
