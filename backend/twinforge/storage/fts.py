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


def reply_matches(db, text, allowed, limit=8):
    """Rank each query independently so short new questions aren't swamped by longer history."""
    # The index stores underscore-separated identifiers as adjacent terms.
    phrases = []

    def identifier(match):
        phrases.append(" ".join(terms(match[0], True)))
        return " "

    rest = re.sub(r"[a-zA-Z0-9]+(?:_[a-zA-Z0-9]+)+", identifier, text[:2048])
    search = " OR ".join(
        filter(None, [*(f'"{p}"' for p in dict.fromkeys(phrases[:32])), expression(rest)])
    )
    if not search:
        return []
    return db.execute(
        """SELECT e.id,e.name,e.type,e.body,e.aliases_json FROM entities_fts f JOIN entities e ON e.id=f.id
           WHERE entities_fts MATCH ? AND e.scope IN (?,?,?)
           ORDER BY bm25(entities_fts,0,8,1),e.id LIMIT ?""",
        (search, *allowed, limit),
    ).fetchall()
