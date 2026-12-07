"""Candidate collection and prompt-block rendering.

Two stages, deliberately separate:

1. **Eligibility** decides what is *legal* for the character (class, pact, subclass,
   level). This is a rules question and the scenario must never widen it.
2. **Ranking** uses the scenario to order an already-legal pool.

Book-of-Shadows lanes are fetched **exhaustively** from indexed metadata rather than by
similarity, because "pick 3" and "pick 2" are hard counts and a vector search cannot be
trusted to return all 48 cantrips. Levelled spells are excluded from the pool entirely:
a Warlock's prepared list does not change on a short rest, so offering them only
invited the model to mis-file them as picks.

Importing this module has no side effects and needs no network.
"""

from __future__ import annotations

import logging
import re

from . import characters, config, llm, spells

# --- RETRIEVAL ---
def dedupe_by_spell(documents):
    """Collapse the many chunks per spell into one hit, best chunk first.

    The index holds 1280 chunks for 544 spells, so a raw k of 30 was really only
    about 13 distinct spells - most of the context budget went to repeated text.
    """
    seen = {}
    for doc in documents:
        key = (doc.metadata.get("spell_name") or doc.metadata.get("filename")
               or doc.page_content[:64])
        if key not in seen:
            seen[key] = doc
    return list(seen.values())


def dedupe_spells(parsed_spells):
    """Drop duplicate spells from an exhaustive lane, preserving order.

    Each spell is stored as several chunks, so a metadata query returns one row per
    chunk and the same spell would otherwise be listed 2-12 times.
    """
    seen = set()
    unique = []
    for spell in parsed_spells:
        key = spell.name.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(spell)
    return unique


def retrieve(db, query: str, where=None, k: int = config.RETRIEVAL_K):
    """Run one filtered similarity search, tolerating fakes and older stores.

    Minimal test doubles implement only ``as_retriever()``, so a missing
    ``similarity_search`` (AttributeError) falls back to the retriever path, as does a
    store that rejects the ``filter`` keyword (TypeError).

    A store that fails *while embedding* raises ``llm.EmbeddingUnavailable`` rather than
    the raw transport error, because a similarity search is the one stage where the
    embeddings server is required even though the index is already on disk. The caller
    cannot tell an empty result from a dead server otherwise.
    """
    kwargs = {"k": k}
    if where:
        kwargs["filter"] = where
    try:
        return _search(db, query, kwargs)
    except llm.EmbeddingUnavailable:
        raise
    except Exception as e:
        failure = llm.embedding_failure(e)
        if failure is not None:
            raise failure from e
        raise


def _search(db, query: str, kwargs: dict):
    try:
        return db.similarity_search(query, **kwargs)
    except (AttributeError, TypeError):
        return db.as_retriever(search_kwargs=kwargs).invoke(query)



def exhaustive_lane(db, where):
    """Return every spell matching ``where``, deduped.

    Prefers a direct metadata query: it is exact and needs no embedding call. Falls
    back to a similarity search so minimal test doubles still work.
    """
    if not where:
        return []
    try:
        payload = db.get(where=where, include=["metadatas"])
    except Exception as e:
        logging.debug(f"Metadata lane unavailable ({e}); using similarity search.")
        return dedupe_spells(
            spells.spell_from_metadata(d.metadata) for d in retrieve(db, "", where, config.RETRIEVAL_K)
        )
    return dedupe_spells(
        spells.spell_from_metadata(m) for m in payload.get("metadatas", [])
    )


def gather_spell_candidates(db, *, character: dict, query: str | None = None) -> dict:
    """Collect the legal Book of Shadows pool for a character.

    Only two things can go in the Book: cantrips and level 1 rituals. Both lanes are
    fetched **exhaustively** rather than by similarity, because "pick 3" and "pick 2"
    are hard counts and a similarity search cannot be trusted to surface every legal
    option.

    Crucially this returns *only* book-eligible spells. An earlier design also passed a
    list of every castable levelled spell for "synergy advice"; a local model then
    picked Misty Step and Daylight as book entries, because a flat spell list invites
    the model to treat it as pickable. Levelled spells add nothing here anyway - a
    Warlock's prepared list does not change on a short rest, so recommending one is not
    actionable.

    The scenario does not decide what is legal. It only ranks which legal candidates
    get their full text put in front of the model.
    """
    known = characters.known_spells(character)
    bucket = {"cantrips": [], "rituals": [], "ranked": []}

    bucket["cantrips"] = exhaustive_lane(db, spells.book_cantrip_filter(exclude_names=known))
    bucket["rituals"] = exhaustive_lane(db, spells.book_ritual_filter(exclude_names=known))

    if query:
        bucket["ranked"] = rank_book_candidates(
            db, query, exclude_names=known, cantrips=len(bucket["cantrips"]), rituals=len(bucket["rituals"])
        )

    logging.info(
        f"Legal pool: {len(bucket['cantrips'])} cantrip(s), "
        f"{len(bucket['rituals'])} level 1 ritual(s), "
        f"{len(bucket['ranked'])} scenario-ranked."
    )
    return bucket


def rank_book_candidates(db, query: str, *, exclude_names, cantrips: int, rituals: int):
    """Order book candidates by scenario relevance, for full-text selection only.

    Each lane is searched separately and the results sampled from both, so the model
    always sees ritual text as well as cantrip text - rituals are the less familiar
    half of the pick.
    """
    per_lane = max(1, config.FULL_TEXT_SPELLS // 2)
    ranked = []
    seen = set()

    for where in (
        spells.book_cantrip_filter(exclude_names=exclude_names),
        spells.book_ritual_filter(exclude_names=exclude_names),
    ):
        hits = dedupe_by_spell(retrieve(db, query, where, k=per_lane))
        for doc in hits[:per_lane]:
            key = doc.metadata.get("spell_name") or doc.metadata.get("filename")
            if key and key not in seen:
                seen.add(key)
                ranked.append(doc)
    return ranked


# The labels the pool is split by. The system prompt names these to the model, so they
# live here rather than being spelled out twice and drifting apart - which is how the
# prompt came to instruct the model about a section that no longer existed.
CANTRIP_SECTION = "CANTRIP OPTIONS - the ONLY cantrips you may put in the book"
RITUAL_SECTION = "LEVEL 1 RITUAL OPTIONS - the ONLY rituals you may put in the book"
MATCHED_SECTION = "SCENARIO-MATCHED OPTIONS (a hint for ranking, still legal)"
AVAILABLE_SECTION = "ALREADY AVAILABLE - do NOT choose these as book picks"


def format_pool(bucket: dict, slot_level: int | None, limit: int | None = None,
                 character: dict | None = None) -> str:
    """Render the book candidate pool handed to the model.

    Only two sections exist, both of them book-eligible. Levelled spells are
    deliberately absent: they cannot go in the book, and the prepared list does not
    change on a short rest, so offering them invited the model to mis-file them as
    picks.
    """
    sections = []

    if bucket.get("cantrips"):
        sections.append(
            f"=== {CANTRIP_SECTION} "
            f"(choose {spells.BOOK_CANTRIP_PICKS} per book) ===\n"
            f"{spells.describe_pool(bucket['cantrips'])}"
        )
    if bucket.get("rituals"):
        sections.append(
            f"=== {RITUAL_SECTION} "
            f"(choose {spells.BOOK_RITUAL_PICKS} per book) ===\n"
            f"{spells.describe_pool(bucket['rituals'])}"
        )

    # If similarity ranking ran, note which options the scenario matched best. This is
    # a hint only - every listed spell remains legal.
    ranked = [spells.spell_from_metadata(d.metadata) for d in bucket.get("ranked", [])]
    if ranked and limit:
        rendered = "\n".join(spells.describe_pool(ranked).splitlines()[:limit])
        sections.append(f"=== {MATCHED_SECTION} ===\n{rendered}")

    if not sections:
        return "(no spells matched the eligibility filter)"
    if slot_level:
        sections.insert(0, f"All of this character's spell slots are level {slot_level}.")

    already = format_already_have(character)
    if already:
        sections.append(already)
    return "\n\n".join(sections)


# Human-readable labels for the per-source breakdown in the prompt. Kept next to the
# field list they annotate so the two cannot drift apart.
KNOWN_SOURCE_LABELS = {
    "Known/Prepared Base Spells": "Warlock picks",
    "Always Prepared Spells": "always prepared (patron, species or subclass)",
    "Cantrips From Other Sources": "from species, background or feats",
    "Free Casts Per Long Rest": "free casts per long rest",
}


def format_already_have(character: dict | None) -> str:
    """Spell out what the character already has, and what the book already holds.

    The sheet spreads this across several fields, so the model has to reconstruct it
    to make a sensible pick - and left to itself it spends book picks on spells the
    character already always has. Stating it once, as a flat list, makes the 'do not
    pick these' rule checkable instead of inferable.
    """
    if not character:
        return ""

    known = characters.known_spells(character)
    current = characters.current_book_spells(character)
    sources = [
        (label, characters.split_names(character.get(field)))
        for field, label in KNOWN_SOURCE_LABELS.items()
        if characters.split_names(character.get(field))
    ]
    if not known and not sources:
        return ""

    lines = [
        f"=== {AVAILABLE_SECTION} ===",
        "The character already has these prepared or always available "
        "(including from species, background and feats):",
    ]
    lines.extend(f"  - {name}" for name in known)
    lines.extend(f"  ({label}: {', '.join(names)})" for label, names in sources)

    if current:
        lines.append("The book CURRENTLY holds: " + ", ".join(current) + ".")
        lines.append(
            "Those are still legal picks - the book is conjured fresh each rest - but "
            "only re-pick one if it genuinely remains the best choice for this scenario."
        )
    return "\n".join(lines)


def format_full_text(bucket: dict, limit: int = config.FULL_TEXT_SPELLS) -> str:
    """Render full page text for the scenario-ranked candidates."""
    blocks = []
    for doc in list(bucket.get("ranked", []))[:limit]:
        meta = doc.metadata
        header = f"[{meta.get('spell_name') or meta.get('filename')} | level {meta.get('level')}]"
        blocks.append(f"{header}\n{doc.page_content}")
    return "\n\n---\n\n".join(blocks)


# How many SRD sections the recommender is given. Small, because this is *grounding* rather
# than retrieval: the pool already decides what is legal, and the rules block exists so the
# model does not invent a rule it half-remembers. Four sections is enough for the rules a
# scenario turns on (a condition, an action, a rest) without crowding out the spell text.
SRD_CONTEXT_SECTIONS = 4

# Terms that identify a rule subject in scenario prose. These are intentionally conservative:
# a generic similarity hit is not useful grounding when it names an unrelated class feature.
_SCENARIO_RULE_TERMS = {
    "grapple": ("grapple", "grappled", "grappling"),
    "cover": ("cover", "half cover", "three-quarters cover", "total cover"),
    "rest": ("short rest", "long rest", "rest"),
    "prone": ("prone",),
    "incapacitated": ("incapacitated",),
    "movement": ("move", "movement", "speed", "difficult terrain"),
}

# These are the rule headings we want when a scenario names a concept. Querying them
# explicitly prevents a generic body mention (for example a class feature that grants cover)
# from displacing the rule that defines Cover itself.
_SCENARIO_RULE_HEADINGS = {
    "grapple": ("grappled", "grappling"),
    "cover": ("cover",),
    "rest": ("short rest", "long rest"),
    "prone": ("prone",),
    "incapacitated": ("incapacitated",),
    "movement": ("movement", "speed", "difficult terrain"),
}


def _scenario_rule_terms(query: str) -> set[str]:
    lowered = query.casefold()
    return {
        key for key, phrases in _SCENARIO_RULE_TERMS.items()
        if any(phrase in lowered for phrase in phrases)
    }


def _rule_relevance(section: dict, terms: set[str]) -> int:
    heading = str(section.get("name") or "").casefold()
    text = str(section.get("text") or "").casefold()
    score = 0
    for term in terms:
        if any(phrase in heading for phrase in _SCENARIO_RULE_HEADINGS[term]):
            score += 6
        elif any(phrase in text for phrase in _SCENARIO_RULE_TERMS[term]):
            score += 1
    return score


def gather_srd_context(db, query: str, *, limit: int = SRD_CONTEXT_SECTIONS) -> list[dict]:
    """SRD sections bearing on the scenario, for the recommender's prompt.

    The recommender's rules grounding used to be the character's class context files alone,
    which describe the class but not the situation. A scenario that turns on being grappled,
    or on a short rest, or on cover, was answered from the model's memory of those rules -
    and a 2014 memory of them is exactly the failure this project is built to avoid.

    Deliberately *not* the heading-anchored matcher. That matcher answers a question, and a
    scenario is not a question: it is a paragraph of prose with no single subject, so
    requiring a heading to name it would return nothing. A similarity search over the
    indexed rulebook is the right shape here - it ranks sections by how much they read like
    the scenario - and the result is labelled as retrieved context rather than as a quoted
    rule, so the model is told what it is.

    Returns ``[]`` rather than raising when the index holds no SRD rows, because a
    recommendation must still be produced without rules grounding - it is a degradation, not
    a failure. A dead *embeddings* server is different: it also kills the ranking lane, so
    it is re-raised instead of being reported as "no rules found".
    """
    from . import search as search_module

    if not query.strip():
        return []
    terms = _scenario_rule_terms(query)
    try:
        results = [search_module.search(
            db, query, mode="vector", limit=max(limit * 4, 12),
            doc_type=spells.DOC_TYPE_SRD,
        )]
        # A paragraph can mention several rules without being the rule that defines them.
        # Give each named concept a small heading-oriented retrieval lane so Cover and
        # Grappling are not competing only against the whole scenario embedding.
        for term in terms:
            heading_query = " ".join(_SCENARIO_RULE_HEADINGS[term])
            results.append(search_module.search(
                db, heading_query, mode="vector", limit=2,
                doc_type=spells.DOC_TYPE_SRD,
            ))
    except llm.EmbeddingUnavailable:
        raise
    except Exception as e:
        logging.warning(f"Could not retrieve SRD context for the scenario ({e}).")
        return []

    sections: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for result in results:
        for hit in result.hits:
            key = (hit.document or "", hit.slug or "")
            if key in seen:
                continue
            seen.add(key)
            sections.append({
                "name": hit.name,
                "document": hit.document,
                "slug": hit.slug,
                "text": hit.text,
                "distance": hit.distance,
                "retrieval_terms": [],
            })

    terms = _scenario_rule_terms(query)
    if terms:
        for section in sections:
            section["retrieval_terms"] = sorted(
                term for term in terms
                if _rule_relevance(section, {term}) > 0
            )
        heading_matches = [
            section for section in sections
            if any(
                any(phrase in str(section.get("name") or "").casefold()
                    for phrase in _SCENARIO_RULE_HEADINGS[term])
                for term in terms
            )
        ]
        relevant = heading_matches or [
            section for section in sections if section["retrieval_terms"]
        ]
        relevant.sort(
            key=lambda section: (
                -_rule_relevance(section, terms),
                section.get("distance") if section.get("distance") is not None else float("inf"),
            )
        )
        sections = relevant
    return sections[:limit]


def format_srd_context(sections) -> str:
    """Render retrieved SRD sections as a prompt block.

    Each section is labelled with the file and heading it came from, because the model is
    told to cite the rule it used and a bare paragraph gives it nothing to cite. The
    heading is also what makes the block checkable by a reader: "Cover" is a rule someone
    can look up, and a paragraph about cover is not.
    """
    sections = list(sections or ())
    if not sections:
        return ""
    blocks = []
    for section in sections:
        where = section.get("document") or "srd"
        blocks.append(f"[{where} > {section['name']}]\n{section['text'].strip()}")
    return "\n\n---\n\n".join(blocks)


