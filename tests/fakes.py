"""Helpers shared by test doubles."""


def drop_ubus_timeout(args):
    """``args`` without a ``ubus -t N`` time limit, in the same sequence type.

    Lets a fake runner match ``("ubus", "call", ...)`` whether or not the
    code under test passes a time limit.
    """
    items = list(args)
    if len(items) >= 3 and items[0] == "ubus" and items[1] == "-t":
        items = [items[0], *items[3:]]
    return tuple(items) if isinstance(args, tuple) else items
