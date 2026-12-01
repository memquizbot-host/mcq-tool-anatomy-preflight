"""Deterministic synthetic demonstration. Uses the original synthetic book only."""
from __future__ import annotations

from .proof import order_unique

FIXTURE_SHA = "74decd45f381cead8d4e9b621d31c77f0e8f0786baaabbb426e94fdc65a9f33c"


class FixtureProvider:
    identity = "synthetic-demonstration/1"

    def __init__(self, book_sha):
        if book_sha != FIXTURE_SHA:
            raise ValueError("The demonstration model works only with the bundled synthetic textbook.")

    def propose(self, payload):
        return self._response(payload, "candidate")

    def verify(self, payload):
        return self._response(payload, "verified")

    @staticmethod
    def _response(payload, stage):
        text = payload["stem"].casefold()
        options = [option.casefold().strip(".") for option in payload["options"]]
        result = [dict(optionIndex=i, judgment="unknown", spanIds=[], rationale="") for i in range(len(options))]
        answer, steps = None, []
        spans = payload["bookSpans"]

        def ids(fragment):
            return tuple(row["id"] for row in spans if fragment.casefold() in row["text"].casefold())

        def mark(index, truth, refs):
            if refs:
                result[index]["judgment"] = truth
                result[index]["spanIds"] = list(refs)

        def choose(option, refs, *, competitors=()):
            if option not in options or not refs:
                return None
            i = options.index(option)
            mark(i, "supported", refs)
            for other in competitors:
                if other in options:
                    mark(options.index(other), "contradicted", refs)
            return i

        if "registry" in text or "authorized markers" in text:
            refs = ids("authorized marker list contains exactly Amber and Violet")
            if refs:
                for i, option in enumerate(options):
                    if i in {item["index"] for item in payload["compoundOptions"]}:
                        continue
                    mark(i, "supported" if option in {"amber", "violet"} else "contradicted", refs)
                conjunction = next((node for node in payload["compoundOptions"] if node["operator"] == "and"), None)
                if conjunction and all(result[i]["judgment"] == "supported" for i in conjunction["references"]):
                    answer = conjunction["index"]
                    mark(answer, "supported", refs)
                elif options.count("amber") == 1 and "violet" not in options:
                    answer = options.index("amber")
        elif "schedule s1" in text:
            refs = order_unique((*ids("Initiate periodic"), *ids("unit inspection.")))
            if len(refs) >= 2:
                answer = choose("initiate periodic unit inspection", refs, competitors=("lock the unit",))
        elif "label does a sealed unit" in text:
            answer = choose("moss", ids("a sealed unit uses the moss label"))
        elif "valid time class" in text:
            refs = ids("Morning and Noon are excluded")
            for i, option in enumerate(options):
                if option in {"morning", "noon"}:
                    mark(i, "contradicted", refs)
        elif "closest value" in text and "storage" in text:
            refs = ids("For storage add 2 units to the baseline")
            if refs and payload["premises"]:
                answer = choose("7 units", refs)
                if answer is not None:
                    steps = [{"claim": "Add 2 units to the 5.2-unit baseline.", "spanIds": list(refs),
                              "premiseIds": [next(iter(payload["premises"]))], "previousStepIndices": []}]
        elif "shuts the apparatus off" in text:
            answer = choose("copper latch", ids("The copper latch disables the unit.")[:1])
        elif "listed for r7" in text:
            refs = (*ids("Code | Action"), *ids("R7 | Reset the counter"))
            if len(refs) >= 2:
                answer = choose("reset the counter", refs)
        necessary = result[answer]["spanIds"] if answer is not None else []
        return {"questionId": payload["questionId"], "outcome": stage if answer is not None else "needs_evidence",
                "polarity": payload["polarity"], "selectedOptionIndex": answer,
                "necessarySpanIds": necessary, "optionJudgments": result, "steps": steps,
                "missingClaims": [], "rationale": ""}
