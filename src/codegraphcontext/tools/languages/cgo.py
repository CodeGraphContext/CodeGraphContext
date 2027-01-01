def _comments_above(node) -> list:
    """The comments that end on the line before *node*, without a blank line between them."""
    found: list = []
    above = node.prev_named_sibling
    while above is not None and above.type == "comment" and above.end_point[0] + 1 == node.start_point[0]:
        before = above.prev_named_sibling
        if before is not None and before.end_point[0] == above.start_point[0]:
            break  # a remark at the end of a line of code
        found.insert(0, above)
        node, above = above, before
    return found
