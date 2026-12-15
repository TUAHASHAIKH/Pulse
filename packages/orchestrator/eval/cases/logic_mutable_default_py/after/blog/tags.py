def add_tag(tag: str, tags: list = []) -> list:
    tag = tag.strip().lower()
    if tag and tag not in tags:
        tags.append(tag)
    return tags


def tags_for(post_title: str) -> list:
    tags = []
    for word in post_title.split():
        if word.startswith("#"):
            tags = add_tag(word[1:], tags)
    return tags
