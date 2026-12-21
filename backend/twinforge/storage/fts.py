import re


def terms(text: str, query=False):
    """CJK bigrams for substring matching, unigrams for one-character searches."""
    for token in re.findall(
        r"[\u3400-\u9fff]+|[^\W_]+", re.sub(r"([\u3400-\u9fff]+)", r" \1 ", text.lower())
    ):
        if "\u3400" <= token[0] <= "\u9fff":
            if not query or len(token) == 1:
                yield from token
            yield from (token[i : i + 2] for i in range(len(token) - 1))
        else:
            yield token


def expression(text):
    return " OR ".join(f'"{t}"' for t in list(dict.fromkeys(terms(text[:2048], True)))[:96])
