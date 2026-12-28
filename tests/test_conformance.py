"""공통 테스트 세트를 노드 전개기로 돌린다. TS 전개기와 같은 파일, 같은 기대값.

세트는 와카아카 저장소 packages/core/conformance의 사본(tests/conformance, 출처는 SOURCE.md)이다.
환경 변수 WAKAAKA_CONFORMANCE에 와카아카 저장소의 그 폴더를 주면 사본 대신 그것으로 돌린다.
"""

import copy
import json
import os
import unittest

from wakaaka_node import expander as X
from wakaaka_node import jcs

CONF = os.environ.get("WAKAAKA_CONFORMANCE") or os.path.join(os.path.dirname(__file__), "conformance")
HAVE = os.path.isdir(CONF)


def load(name):
    with open(os.path.join(CONF, name), encoding="utf-8") as f:
        return json.load(f, parse_constant=lambda n: (_ for _ in ()).throw(ValueError(n)))


def run(bundle, limits, seed):
    try:
        return {"text": X.Expander(bundle, limits).expand(seed)}
    except X.ExpandError as e:
        return {"error": e.code}


def expand_cases():
    d = os.path.join(CONF, "expand")
    return [(f, load("expand/" + f)) for f in sorted(os.listdir(d)) if f.endswith(".json")]


@unittest.skipUnless(HAVE, "공통 테스트 세트가 없음")
class Syntax(unittest.TestCase):
    def test_cases(self):
        cases = load("syntax.json")["cases"]
        for c in cases:
            with self.subTest(c["name"]):
                try:
                    if X.is_comment(c["text"]):
                        got = {"comment": True}  # SPEC 2.4: 주석은 구문 트리가 아니라 "주석"
                        self.assertEqual(X.parse(c["text"], c.get("mode", "stored")), [])
                    else:
                        got = {"ast": X.to_common(X.parse(c["text"], c.get("mode", "stored")))}
                except X.ExpandError as e:
                    got = {"error": e.code}
                if "ok" in c["expect"]:
                    self.assertIn("ast", got)
                else:
                    self.assertEqual(got, c["expect"])
        self.assertGreaterEqual(len(cases), 107)

    def test_numbering_is_preorder(self):
        nodes = X.parse("${w:AAAAAAAAAAAA}{a|{b|${w:BBBBBBBBBBBB}}|c}x${w:CCCCCCCCCCCC}")
        got = []
        todo = [nodes]
        while todo:  # 위치 순서와 무관하게 번호만 모은다
            for n in todo.pop():
                if not isinstance(n, str):
                    got.append(n.pos)
                    if isinstance(n, X.Choice):
                        todo.extend(n.alts)
        self.assertEqual(sorted(got), [0, 1, 2, 3, 4])
        self.assertEqual([n.pos for n in nodes if not isinstance(n, str)], [0, 1, 4])
        self.assertEqual(X.refs_in(nodes[1].alts[1])[0].pos, 3)  # {b|${w:B}} 안의 참조

    def test_huge_weight_digits(self):
        for t in ["{" + "1" * 5000 + "*a}", "{" + "0" * 5000 + "1*a}"]:
            if t.startswith("{0"):
                self.assertEqual(X.to_common(X.parse(t)), [{"choice": [["a"]], "w": [1]}])
            else:
                with self.assertRaises(X.ExpandError) as e:
                    X.parse(t)
                self.assertEqual(e.exception.code, "E_CHOICE_WEIGHT")


@unittest.skipUnless(HAVE, "공통 테스트 세트가 없음")
class Primitives(unittest.TestCase):
    def test_vectors(self):
        p = load("primitives.json")
        hx = lambda v: format(v, "016x")  # noqa: E731
        n = 0
        for c in p["fnv1a64"]:
            self.assertEqual(hx(X.fnv1a64(c["in"].encode("utf-8"))), c["out"]); n += 1
        for c in p["mix64"]:
            self.assertEqual(hx(X.mix64(int(c["in"], 16))), c["out"]); n += 1
        for c in p["splitmix64"]:
            rng = X.SplitMix64(int(c["seed"]))
            self.assertEqual([hx(rng.next()) for _ in range(8)], c["out"]); n += 1
        for c in p["derive"]:
            self.assertEqual(hx(X.derive(int(c["seed"]), c["label"])), c["out"]); n += 1
        for c in p["H"]:
            s = int(c["seed"])
            for label in c["labels"]:
                s = X.derive(s, label)
            self.assertEqual(hx(s), c["out"]); n += 1
        for c in p["bounded"]:
            rng = X.SplitMix64(int(c["seed"]))
            self.assertEqual([str(rng.bounded(int(m))) for m in c["n"]], c["out"]); n += 1
        for c in p["sample"]:
            self.assertEqual(X.sample(X.SplitMix64(int(c["seed"])), c["weights"], c["k"]), c["out"]); n += 1
        for c in p["cleanup"]:
            self.assertEqual(X.cleanup(c["in"]), c["out"]); n += 1
        self.assertGreaterEqual(n, 56)


# SPEC 4.3 성질 검사용 변형


def reversed_items(b):
    b = copy.deepcopy(b)
    for d in b["docs"].values():
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            d["items"].reverse()
    return b


def inlined_refs(b):
    b = copy.deepcopy(b)
    for d in b["docs"].values():
        for it in d.get("items", []) if isinstance(d, dict) else []:
            if isinstance(it, dict) and isinstance(it.get("ref"), dict) and not it.get("spread") and list(it["ref"]) == ["wildcard"]:
                it["text"] = "${w:%s}" % it.pop("ref")["wildcard"]
                it.pop("spread", None)
    return b


def one_weights(b):
    """가중치를 안 적은 선택지 보기 맨 앞에 1*을 넣는다(파서 결과를 그대로 다시 쓰지 않고 글자로 넣음)"""
    b = copy.deepcopy(b)

    def add(text):
        out, i, n, depth, start = [], 0, len(text), 0, False
        while i < n:
            if start:
                start = False
                j = i
                while j < n and text[j] in "0123456789.":
                    j += 1
                if not (j > i and j < n and text[j] == "*"):
                    out.append("1*")
            c, nxt = text[i], text[i + 1] if i + 1 < n else ""
            if c == "\\" and nxt and (nxt in "{}$\\" or (depth and nxt == "|")):
                out.append(text[i : i + 2]); i += 2
            elif c == "$" and nxt == "{":
                j = text.find("}", i + 2)
                j = n - 1 if j < 0 else j
                out.append(text[i : j + 1]); i = j + 1
            elif c == "{" or (c == "|" and depth):
                depth += c == "{"; out.append(c); start = True; i += 1
            elif c == "}" and depth:
                depth -= 1; out.append(c); i += 1
            else:
                out.append(c); i += 1
        if start:
            out.append("1*")
        return "".join(out)

    for d in b["docs"].values():
        for it in d.get("items", []) if isinstance(d, dict) else []:
            if isinstance(it, dict) and isinstance(it.get("text"), str):
                it["text"] = add(it["text"])
    return b


def traced(bundle, limits, seed):
    """뽑기(문서 뽑기와 선택지)마다 (가중치, k, 뽑힌 것)을 기록한다"""
    log, orig = [], X.sample

    def rec(rng, weights, k):
        picks = orig(rng, weights, k)
        log.append((tuple(weights), k, tuple(picks)))
        return picks

    X.sample = rec
    try:
        run(bundle, limits, seed)
    finally:
        X.sample = orig
    return log


def marked_texts(b):
    """모든 텍스트 끝에 §를 붙인다. 뽑기가 텍스트를 보지 않으면 뽑기 기록이 같다(성질 2)"""
    b = copy.deepcopy(b)
    for d in b["docs"].values():
        for it in d.get("items", []) if isinstance(d, dict) else []:
            if isinstance(it, dict) and isinstance(it.get("text"), str):
                it["text"] += "§"
    return b


def _is_comment_item(it):
    return isinstance(it, dict) and isinstance(it.get("text"), str) and X.is_comment(it["text"])


def without_comments(b):
    """주석 항목을 모두 뺀다(성질 6)"""
    b = copy.deepcopy(b)
    for d in b["docs"].values():
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            d["items"] = [it for it in d["items"] if not _is_comment_item(it)]
    return b


def with_comment(b):
    """문서마다 문법 오류·없는 참조·이름 참조가 든 주석 항목을 하나 더한다(성질 6)"""
    b = copy.deepcopy(b)
    for d in b["docs"].values():
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            d["items"].insert(len(d["items"]) // 2, {"id": "zzComment01", "text": "# {broken ${w:Wnowhere0000} ${이름}", "w": 7})
    return b


@unittest.skipUnless(HAVE, "공통 테스트 세트가 없음")
class Expand(unittest.TestCase):
    def test_cases(self):
        runs = 0
        for fn, case in expand_cases():
            for r in case["runs"]:
                with self.subTest(f"{fn} seed={r['seed']}"):
                    exp = {k: r[k] for k in ("text", "error") if k in r}
                    self.assertEqual(run(case["bundle"], case.get("limits"), int(r["seed"])), exp)
                runs += 1
        self.assertGreaterEqual(runs, 312)

    def test_properties(self):
        n = 0
        for fn, case in expand_cases():
            lim = case.get("limits")
            variants = [reversed_items(case["bundle"]), inlined_refs(case["bundle"]), one_weights(case["bundle"])]
            marked = marked_texts(case["bundle"])
            for r in case["runs"]:
                if "text" not in r:
                    continue
                seed = int(r["seed"])
                for i, vb in enumerate(variants):
                    self.assertEqual(run(vb, lim, seed), {"text": r["text"]}, f"{fn} seed={seed} variant {i}")
                nolen = dict(lim or {}, maxLength=1 << 60)  # 글자 수 상한은 텍스트에 달려 있으므로 끄고 견준다
                self.assertEqual(traced(marked, nolen, seed), traced(case["bundle"], nolen, seed), f"{fn} seed={seed} marked")
                for name, vb in (("without-comments", without_comments(case["bundle"])), ("with-comment", with_comment(case["bundle"]))):
                    self.assertEqual(run(vb, lim, seed), {"text": r["text"]}, f"{fn} seed={seed} {name}")
                    self.assertEqual(traced(vb, lim, seed), traced(case["bundle"], lim, seed), f"{fn} seed={seed} {name} trace")
                n += 1
        self.assertGreater(n, 150)

    def test_worst_case_depth_without_recursion_limit_change(self):
        import sys

        limit = sys.getrecursionlimit()
        ids = ["c%011d" % i for i in range(17)]
        docs, lock = {}, {}
        for i, wid in enumerate(ids):
            inner = "x" if i == 16 else "${w:%s}" % ids[i + 1]
            docs["h%011d" % i] = {"schema": 1, "items": [{"id": "a", "text": "{" * 64 + inner + "}" * 64}]}
            lock[wid] = "h%011d" % i
        self.assertEqual(X.expand({"format": 1, "root": "h%011d" % 0, "lock": lock, "docs": docs}, 1), "x")
        self.assertEqual(sys.getrecursionlimit(), limit)


def ref_doc(wid, n, **extra):
    return {"schema": 1, "items": [{"id": "i%d" % i, "ref": {"wildcard": wid}, **extra} for i in range(n)]}


class Limits(unittest.TestCase):
    """기본 상한(SPEC 5절)에서 큰 묶음이 멈춘다. 상한이 없으면 끝나지 않거나 메모리를 다 쓴다."""

    def bundle(self, root, **docs):
        ids = {n: n * 12 for n in docs}
        return {"format": 1, "root": "root", "lock": {w: "doc" + n for n, w in ids.items()}, "docs": {"root": root, **{"doc" + n: d for n, d in docs.items()}}}

    def test_nested_spreads_stop_while_building_the_pool(self):
        names = "ABCDEFGHIJ"
        docs = {n: ref_doc(names[i + 1] * 12, 20, spread=True) if i < 9 else {"schema": 1, "items": [{"id": "x", "text": "x"}]} for i, n in enumerate(names)}
        b = self.bundle({"schema": 1, "items": [{"id": "a", "text": "ok", "w": 1000000}, {"id": "b", "ref": {"wildcard": "A" * 12}}]}, **docs)
        ex = X.Expander(b)
        # 큰 하위가 뽑히지 않는 seed에서는 오류가 아니고, 뽑히는 seed에서만 멈춘다. 멈춘 뒤에도 다시 쓸 수 있다
        self.assertEqual(ex.expand(1), "ok")
        b["docs"]["root"]["items"][0]["w"] = 0
        ex = X.Expander(b)
        for _ in range(2):
            with self.assertRaises(X.ExpandError) as e:
                ex.expand(1)
            self.assertEqual(e.exception.code, "E_BUDGET")

    def test_large_text_and_many_entries(self):
        refs = "${w:AAAAAAAAAAAA} "
        for doc, n in [({"schema": 1, "items": [{"id": "x", "text": "a, " * 80000}]}, 100),
                       ({"schema": 1, "items": [{"id": "i%d" % i, "text": "x"} for i in range(5000)]}, 9000),
                       ({"schema": 1, "items": [{"id": "x", "text": "{" + "|" * 250000 + "}"}]}, 9000)]:
            b = self.bundle({"schema": 1, "items": [{"id": "r", "text": refs * n}]}, A=doc)
            self.assertEqual(run(b, None, 1), {"error": "E_BUDGET"})

    def test_tree_sampling_equals_scan(self):
        import random

        rnd = random.Random(20261228)
        for _ in range(400):
            n = rnd.randint(1, 300)
            weights = [rnd.choice([1, 1, 2, 7, X.MAX_WEIGHT]) for _ in range(n)]
            k, seed = rnd.randint(1, n + 3), rnd.getrandbits(64)
            a, b = X.SplitMix64(seed), X.SplitMix64(seed)
            self.assertEqual(X._sample_tree(a, weights, k), X._sample_scan(b, weights, k))
            self.assertEqual(a.state, b.state)


@unittest.skipUnless(HAVE, "공통 테스트 세트가 없음")
class Hash(unittest.TestCase):
    def test_vectors(self):
        h = load("hash.json")
        parse = lambda s: json.loads(s, parse_constant=lambda n: (_ for _ in ()).throw(ValueError(n)))  # noqa: E731
        for c in h["base62"]:
            self.assertEqual(jcs.base62_43(bytes.fromhex(c["in"])), c["out"], c["name"])
        for c in h["jcs"]:
            self.assertEqual(jcs.canonicalize(parse(c["input"])), c["out"], c["name"])
        for c in h["hash"]:
            doc = parse(c["input"])
            self.assertEqual(jcs.canonicalize(doc), c["jcs"], c["name"])
            self.assertEqual(jcs.content_hash(doc), c["out"], c["name"])
        self.assertEqual(len(h["base62"]) + len(h["jcs"]) + len(h["hash"]), 19)


if __name__ == "__main__":
    unittest.main()
