import re
import itertools

def normalize(text):
    return re.sub(r"\s+", " ", (text or "").casefold()).strip()


def content(item):
    return item.get("text", "") or ""


def signature(item):
    return (normalize(item.get("text", "")),)


def tokens(text):
    return set(re.findall(r"[\w]+", normalize(text)))


def guards(a, b):
    """Conservative veto, not a proof of equivalence. No contest-specific fields."""
    def features(item):
        parts = []
        part = (item["text"] or "").casefold()
        part = re.sub(r"(?m)^\s*\d+(?:\.\d+)+(?:[.)])?(?=\s|$)", "", part)
        part = re.sub(r"(?m)^\s*\d+[.)]\s+", "", part)
        part = re.sub(r"\[s\d+\]", "", part)
        parts.append(part)
        text = " ".join(parts)
        numbers = set(re.findall(r"\d+(?:[.,]\d+)*", text))
        bounds = {key for key, regex in {
            "lower": r"не менее|не ниже|как минимум",
            "upper": r"не более|не выше|не должен превыш|не превыш",
            "inclusive": r"включительн",
            "exclusive": r"исключая|строго менее|строго больше",
            "exception": r"кроме|за исключением|необязател|не обязател",
            "prohibited": r"не допуска|запрещ|не разреш",
        }.items() if re.search(regex, text)}
        return numbers, bounds
    fa, fb = features(a), features(b)
    return [name for index, name in enumerate(["different_numbers", "different_qualifiers"]) if fa[index] != fb[index]]


def candidates(items):
    pairs = []
    for i, j in itertools.combinations(range(len(items)), 2):
        a, b = items[i], items[j]
        ta, tb = tokens(content(a)), tokens(content(b))
        similarity = len(ta & tb) / max(1, len(ta | tb))
        shared = bool(set(a["source_ids"]) & set(b["source_ids"]))
        if signature(a) == signature(b) or similarity >= .32 or (shared and similarity >= .18):
            pairs.append({"a": i, "b": j, "similarity": similarity, "veto": guards(a, b)})
    return pairs


def cluster(items, duplicates):
    """Complete-link: never join a chain whose endpoints weren't duplicates."""
    groups = []
    for index in range(len(items)):
        for group in groups:
            if all(tuple(sorted((index, member))) in duplicates for member in group):
                group.append(index)
                break
        else:
            groups.append([index])
    return groups


JUDGE_SCHEMA = {"type": "object", "properties": {
    "relation": {"type": "string", "enum": ["duplicate", "complement", "different", "conflict", "uncertain"]},
    "reason": {"type": "string"}}, "required": ["relation", "reason"], "additionalProperties": False}


