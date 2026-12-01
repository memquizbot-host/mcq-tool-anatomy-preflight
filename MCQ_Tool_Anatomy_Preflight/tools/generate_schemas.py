"""Generate the three portable JSON Schema documents."""
import json
from pathlib import Path
root = Path(__file__).resolve().parents[1] / "schemas"
def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
def array(items):
    return {"type": "array", "items": items}
def enum(*values):
    return {"enum": list(values)}
def nullable(value):
    return {"anyOf": [value, {"type": "null"}]}
def write(name, schema, definitions=None):
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": name, **schema}
    if definitions:
        schema["$defs"] = definitions
    (root / (name + ".schema.json")).write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
def ref(name):
    return {"$ref": "#/$defs/" + name}
string = {"type": "string"}
positive = {"type": "integer", "minimum": 1}
count = {"type": "integer", "minimum": 0}
boolean = {"type": "boolean"}
strings = array(string)
status = enum("supported_direct", "supported_inferred", "unsupported", "review", "pending", "manual_override")
kind = enum("single_best", "true_false", "unknown")
judgment = enum("supported", "contradicted", "unknown")
confidence = enum("high", "medium", "low", "unassessed")
digest = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
option_judgment = obj(optionIndex=count, judgment=judgment, spanIds=strings, rationale=string)
step = obj(claim=string, spanIds=strings, premiseIds=strings, previousStepIndices=array(count))
write("platform-export", obj(generatedBy=string, syllabusBasis=string, originalQuestionCount=count,
    questionCount=count, hasSectionTitles=boolean, policy=obj(priority=string, deduplication=string,
    errors=string, selection=string), questions=array(ref("question"))),
    {"question": obj(index=positive, questionNumber=string, sectionTitle=string, question=string,
    options={"type": "array", "items": string, "minItems": 2}, correctAnswerIndex=count,
    correctAnswerText=string, explanation=string)})
write("model-response", obj(questionId=string, outcome=enum("candidate", "needs_evidence", "conflict",
    "verified", "rejected"), polarity=enum("positive", "negative", "ambiguous"),
    selectedOptionIndex=nullable(count), necessarySpanIds=strings,
    optionJudgments=array(ref("optionJudgment")), steps={"type": "array", "items": ref("step"), "maxItems": 2},
    missingClaims=strings, rationale=string), {"optionJudgment": option_judgment, "step": step})
bbox = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1},
        "minItems": 4, "maxItems": 4}
pos = obj(page=positive, lineRank=positive)
write("evidence-export", obj(schemaVersion=string, projectId=string, revision=positive, book=ref("book"),
    engine=ref("engine"), counts=ref("counts"), outline=array(ref("node")), spans=array(ref("span")),
    questions=array(ref("item")), unparsed=array(ref("fragment"))), {
    "book": obj(name=string, sha256=digest, physicalPages=positive),
    "engine": obj(extractor=string, ocr=string, embedding=string, model=string, prompt=string, policy=string),
    "counts": obj(occurrences=count, canonical=count, duplicates=count, supported=count, unsupported=count,
                  review=count, pending=count, manualOverride=count, unparsed=count),
    "node": obj(id=string, parentId=nullable(string), title=string, actualHeading=nullable(string),
                start=nullable(ref("position")), endExclusive=nullable(ref("position")), source=enum("toc", "inferred", "human"),
                confidence=confidence, printedHint=nullable(string)),
    "span": obj(id=string, bookSha256=digest, page=positive, lineRank=positive, bbox=bbox, excerpt=string,
                source=enum("text", "ocr", "table", "note"), quality=confidence, dependsOnSpanIds=strings),
    "occurrence": obj(id=string, file=string, originalNumber=nullable(string), sourceLabels=strings, rawStem=string,
                      caseText=string, rawOptions=strings, importOrdinal=count,
                      firstInputPage=nullable(positive), lastInputPage=nullable(positive),
                      firstInputLine=nullable(positive), lastInputLine=nullable(positive), repairs=strings),
    "item": obj(id=string, representativeOccurrenceId=string, occurrenceList=array(ref("occurrence")),
                kind=kind, status=status, reasons=strings, confidence=confidence, confidenceReasons=strings,
                chapterIds=strings, chapterPath=strings, otherChapterPaths=array(strings), anchor=nullable(ref("position")),
                importOrdinal=count, proof=nullable(ref("proof")), partialSpanIds=strings,
                optionJudgments=array(ref("optionJudgment")), overrides=array(ref("override")),
                selectedOptionIndex=nullable(count), platformIndex=nullable(positive), coverage=ref("coverage")),
    "proof": obj(id=string, direct=boolean, necessarySpanIds=strings, additionalSpanIds=strings,
                 questionPremises=array(obj(id=string, text=string)),
                 steps={"type":"array","items":ref("step"),"maxItems":2}, explanation=string),
    "override": obj(reviewer=string, timestamp=string, reason=string, previousStatus=status, newStatus=status,
                    oldDecisionDigest=digest, newDecisionDigest=digest, spanIds=strings),
    "coverage": obj(widened=boolean, incomplete=boolean, searchLimits=strings, queriesRun=count),
    "fragment": obj(file=string, inputPage=nullable(positive), inputLine=nullable(positive), text=string, reason=string),
    "optionJudgment": option_judgment, "step": step, "position": pos})
