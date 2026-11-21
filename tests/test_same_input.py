"""같은 입력이면 다시 받지 않는다 (DESIGN 8절, 2026-11-22).

- 전개 기억(memo): 같은 입력으로 이미 전개했으면 서버를 부르지 않는다. 기억이 없을 때(memo=None)와 결과가 같다.
- 링크 입력 노드: 훅이 실행 입력을 고정하고, 실행 때 채운 값을 기억했다가 ComfyUI 캐시가 노드를 건너뛰는 큐에서 다시 써 넣는다.
"""

import copy
import json
import unittest

from wakaaka_node import client, fill, hook, ids, node, text as T
from wakaaka_node.expander import expand
from wakaaka_node.memo import Memo
from wakaaka_node.settings import Settings

from .fakeserver import FakeServer
from .test_local_mode import Base as LocalBase
from .test_local_mode import ROOT, make_bundle, meta, raw
from .test_text import EYES, HAIR, USER_ITEMS
from .test_text import Base as TextBase


class MemoBasics(unittest.TestCase):
    def test_keeps_recent(self):
        m = Memo(size=3)
        for k in "abc":
            m.put(k, k.upper())
        self.assertEqual(m.get("a"), "A")  # 읽으면 최근 것이 된다
        m.put("d", "D")
        self.assertEqual([m.get(k) for k in "abcd"], ["A", None, "C", "D"])
        self.assertEqual(len(m), 3)
        m.clear()
        self.assertEqual((len(m), m.get("a")), (0, None))


class WildcardMemo(LocalBase):
    def paths(self, srv):
        return [q["path"] for q in srv.requests]

    def test_same_input_is_not_fetched_again(self):
        b = make_bundle()
        for mode, per_call in (("local", 2), ("server", 2)):
            client.forget_failures()
            memo = Memo()
            extra = {f"/api/w/{ROOT}/resolve?seed={s}": (200, {"text": expand(b, s), "seed": str(s), "root": b["root"], "lock": b["lock"]}, 0) for s in (5, 6)}
            with self.server(b, extra) as srv:
                s = Settings(mode, srv.url)
                first = fill.fill(ROOT, 5, True, "", s, cache=self.cache, memo=memo)
                n = len(srv.requests)
                self.assertEqual(n, per_call, mode)
                again = fill.fill(ROOT, 5, True, "", s, cache=self.cache, memo=memo)
                self.assertEqual(len(srv.requests), n, mode)  # 서버를 부르지 않는다
                self.assertEqual((again.text, again.lock, again.version, again.source), (first.text, first.lock, first.version, "memo"), mode)
                # lock 위젯에 무엇이 들어 있어도 follow_latest가 켜져 있으면 같은 입력이다(화면 갱신 뒤의 다음 큐)
                fill.fill(ROOT, 5, True, ids.dump_lock_value(first.lock, first.version), s, cache=self.cache, memo=memo)
                self.assertEqual(len(srv.requests), n, mode)
                other = fill.fill(ROOT, 6, True, "", s, cache=self.cache, memo=memo)  # seed가 바뀌면 받는다
                self.assertEqual((len(srv.requests), other.source), (n + per_call, mode), mode)

    def test_same_result_with_and_without_memo(self):
        b = make_bundle()
        memo = Memo()
        with self.server(b) as srv:
            s = Settings("local", srv.url)
            for seed in [0, 1, 7, 7, 1, (1 << 64) - 1, 0]:
                a = fill.fill(ROOT, seed, True, "", s, cache=self.cache)
                m = fill.fill(ROOT, seed, True, "", s, cache=self.cache, memo=memo)
                self.assertEqual((m.wid, m.text, m.lock, m.version), (a.wid, a.text, a.lock, a.version), seed)

    def test_web_edit_shows_when_seed_changes(self):
        old, new = make_bundle(("black hair",)), make_bundle(("white hair",))
        memo = Memo()
        with self.server(old) as srv:
            s = Settings("local", srv.url)
            seeds = [x for x in range(40) if "hair" in expand(old, x)][:2]
            first = fill.fill(ROOT, seeds[0], True, "", s, cache=self.cache, memo=memo)
            srv.routes.update({f"/api/w/{ROOT}/meta": (200, meta(new, 5), 0), f"/api/w/{ROOT}/bundle": (200, raw(new), 0)})
            same = fill.fill(ROOT, seeds[0], True, "", s, cache=self.cache, memo=memo)
            self.assertEqual((same.text, same.lock, same.version), (first.text, old["lock"], 4))  # 같은 seed: 앞의 결과
            nxt = fill.fill(ROOT, seeds[1], True, "", s, cache=self.cache, memo=memo)
            self.assertEqual((nxt.text, nxt.lock, nxt.version), (expand(new, seeds[1]), new["lock"], 5))  # seed가 바뀌면 최신
            self.assertIn("white hair", nxt.text)

    def test_key_has_mode_url_and_fixed_lock(self):
        b = make_bundle()
        memo = Memo()
        with self.server(b) as srv, self.server(b) as srv2:
            fill.fill(ROOT, 5, True, "", Settings("local", srv.url), cache=self.cache, memo=memo)
            n = len(srv.requests)
            fill.fill(ROOT, 5, True, "", Settings("local", srv2.url), cache=self.cache, memo=memo)  # 다른 서버
            self.assertEqual(len(srv2.requests), 2)
            # follow_latest를 끄고 그 ID의 lock이 있으면 다른 열쇠다(캐시에 문서가 있어 로컬 모드는 서버를 부르지 않는다)
            fixed = ids.dump_lock_value(b["lock"], 2)
            r = fill.fill(ROOT, 5, False, fixed, Settings("local", srv.url), cache=self.cache, memo=memo)
            self.assertEqual((r.version, r.source, len(srv.requests)), (2, "local", n))
            r = fill.fill(ROOT, 5, False, fixed, Settings("local", srv.url), cache=self.cache, memo=memo)
            self.assertEqual((r.version, r.source), (2, "memo"))
            r = fill.fill(ROOT, 5, False, ids.dump_lock_value(b["lock"], 3), Settings("local", srv.url), cache=self.cache, memo=memo)
            self.assertEqual((r.version, r.source), (3, "local"))

    def test_offline_results_and_errors_are_not_remembered(self):
        b = make_bundle()
        memo = Memo()
        with self.server(b) as srv:
            s = Settings("local", srv.url)
            fill.fill(ROOT, 1, True, "", s, cache=self.cache)  # 캐시만 채운다(기억 없이)
            good = dict(srv.routes)
            srv.routes.update({k: (503, {}, 0) for k in good})
            off = fill.fill(ROOT, 5, True, "", s, cache=self.cache, memo=memo)
            self.assertEqual((off.source, len(memo)), ("cache", 0))
            srv.routes.update(good)
            client.forget_failures()
            on = fill.fill(ROOT, 5, True, "", s, cache=self.cache, memo=memo)  # 서버가 돌아오면 다시 받는다
            self.assertEqual((on.source, len(memo)), ("local", 1))
            srv.routes[f"/api/w/{ROOT}/bundle"] = (404, {"error": {"code": "E_NOT_FOUND"}}, 0)
            for _ in range(2):
                with self.assertRaises(fill.FillError):
                    fill.fill(ROOT, 6, True, "", s, cache=self.cache, memo=memo)
            self.assertEqual(len(memo), 1)

    def test_unknown_version_is_fetched_again(self):
        b = make_bundle()
        memo = Memo()
        with self.server(b, {f"/api/w/{ROOT}/meta": (200, {**meta(b), "hash": "x" * 12}, 0)}) as srv:
            s = Settings("local", srv.url)
            r = fill.fill(ROOT, 5, True, "", s, cache=self.cache, memo=memo)
            self.assertEqual((r.version, len(memo)), (None, 0))  # 그 사이 새 버전이 저장돼 번호를 모름: 기억하지 않는다


class TextMemo(TextBase):
    def fill(self, text, seed=0, refs="", settings=None, memo=None):
        return T.fill_text(text, seed, refs, settings or self.settings, cache=self.cache, userlists=self.users, memo=memo)

    def test_same_input_is_not_fetched_again(self):
        memo = Memo()
        t = "${hair}, ${Eyes}, {a|b|c}"
        first = self.fill(t, 3, memo=memo)
        self.assertEqual((len(self.requests("/api/users/")), len(self.requests("/bundle"))), (1, 2))
        refs = T.dump_refs_value(first.refs, first.lock)
        self.users.forget()
        again = self.fill(t, 3, refs, memo=memo)  # 화면 갱신 뒤의 다음 큐: refs에 이름 표와 lock이 채워져 온다
        self.assertEqual((len(self.requests("/api/users/")), len(self.requests("/bundle"))), (1, 2))
        self.assertEqual((again.text, again.refs, again.lock, again.source), (first.text, first.refs, first.lock, "memo"))
        self.fill(t, 4, refs, memo=memo)  # seed가 바뀌면 받는다
        self.assertEqual(len(self.requests("/bundle")), 4)
        self.fill(t + ", x", 3, refs, memo=memo)  # 텍스트가 바뀌어도 받는다
        self.assertEqual(len(self.requests("/bundle")), 6)

    def test_same_result_with_and_without_memo(self):
        memo = Memo()
        for t in ["${hair}, ${Eyes}", "plain , text", "{a|b}  ,x", "# 주석\n${girl preset}"]:
            for seed in [0, 5, 5, 0, (1 << 64) - 1]:
                a, m = self.fill(t, seed), self.fill(t, seed, memo=memo)
                self.assertEqual((m.text, m.refs, m.lock), (a.text, a.refs, a.lock), (t, seed))

    def test_key_is_the_text_after_names_become_ids(self):
        memo = Memo()
        a = self.fill("${hair}, x", 2, memo=memo)
        n = len(self.requests("/bundle"))
        # 주석 줄, 이름의 대소문자, ${w:ID} 직접 쓰기는 ID로 바꾼 텍스트가 같다
        for t in ["# 메모\n${hair}, x", "${HAIR}, x", "${w:%s}, x" % HAIR]:
            r = self.fill(t, 2, memo=memo)
            self.assertEqual((r.text, r.source), (a.text, "memo"), t)
        self.assertEqual(len(self.requests("/bundle")), n)
        # 같은 이름이 다른 ID를 가리키면(다른 사람의 워크플로) 다른 입력이다
        other = self.fill("${hair}, x", 2, T.dump_refs_value({"hair": EYES}, {}), memo=memo)
        self.assertEqual((other.source, other.refs), ("local", {"hair": EYES}))
        self.assertNotEqual(other.text, a.text)
        # 다른 서버 주소도 다른 입력이다
        with FakeServer(self.world.routes({"mine": USER_ITEMS})) as srv2:
            r = self.fill("${hair}, x", 2, settings=Settings("server", srv2.url, "mine"), memo=memo)
            self.assertEqual((r.source, len(srv2.requests) > 0), ("local", True))

    def test_offline_results_and_errors_are_not_remembered(self):
        memo = Memo()
        refs = T.dump_refs_value({"hair": HAIR}, {})
        self.fill("${hair}", 9, refs)  # 캐시만 채운다(기억 없이)
        good = dict(self.srv.routes)
        self.srv.routes.update({k: (503, {}, 0) for k in good})
        off = self.fill("${hair}", 1, refs, memo=memo)
        self.assertEqual((off.source, len(memo)), ("cache", 0))
        self.srv.routes.update(good)
        client.forget_failures()
        self.assertEqual((self.fill("${hair}", 1, refs, memo=memo).source, len(memo)), ("local", 1))
        for _ in range(2):
            with self.assertRaises(T.FillError):
                self.fill("${nope}", 1, memo=memo)
        self.assertEqual(len(memo), 1)


class Pinned(TextBase):
    """링크 입력 노드: 훅이 실행 입력을 고정한다. 화면이 갱신돼 result·refs·text·lock 위젯이 바뀌어도 ComfyUI 캐시 열쇠(입력)가 같다."""

    def resolve(self, text, refs):
        return T.resolve_refs(text, refs, self.settings, userlists=self.users)

    def hooked(self, inputs, cls="WakaakaTextSimple"):
        p = {"prompt": {"7": {"class_type": cls, "inputs": dict(inputs)}, "18": {"class_type": "SeedNode", "inputs": {"seed": 1}}}}
        hook.on_prompt(p, lambda *a: self.fail("링크면 전개하지 않는다"), None, "tok", lambda *a: self.fail("링크면 전개하지 않는다"), self.resolve, Memo())
        return p["prompt"]["7"]["inputs"]

    def test_text_node_inputs_do_not_follow_the_screen(self):
        t = "${hair}, 1girl, ${Eyes}"
        table = T.dump_refs_value({"hair": HAIR, "Eyes": EYES}, {})
        want = {"text": t, "seed": ["18", 0], "result": "", "refs": table}
        r = T.fill_text(t, 1, "", self.settings, cache=self.cache, userlists=self.users)
        screens = [
            {"result": "", "refs": ""},  # 처음: 손으로 친 이름은 훅이 그 자리에서 해석한다
            {"result": r.text, "refs": T.dump_refs_value(r.refs, r.lock)},  # 실행 뒤 화면에 채워진 값
            {"result": "other seed's result", "refs": T.dump_refs_value(r.refs, {HAIR: "x" * 12})},  # 다른 seed·다른 버전의 기록
            {"refs": T.dump_refs_value({**r.refs, "unused": HAIR}, r.lock)},  # 텍스트에 없는 이름, result 없음(API)
        ]
        for cls in ("WakaakaText", "WakaakaTextSimple"):
            for scr in screens:
                self.assertEqual(self.hooked({"text": t, "seed": ["18", 0], **scr}, cls), want, (cls, scr))
        # 고정한 입력으로 실행하면 값으로 들어온 노드와 결과가 같다
        got = T.fill_text(t, 1, want["refs"], self.settings, cache=self.cache, userlists=self.users)
        self.assertEqual((got.text, got.refs, got.lock), (r.text, r.refs, r.lock))

    def test_text_link_keeps_only_the_table(self):
        refs = T.dump_refs_value({"hair": HAIR}, {HAIR: "x" * 12})
        got = self.hooked({"text": ["9", 0], "seed": 3, "result": "old", "refs": refs})
        self.assertEqual(got, {"text": ["9", 0], "seed": 3, "result": "", "refs": T.dump_refs_value({"hair": HAIR}, {})})
        got = self.hooked({"text": "${hair}", "seed": 3, "result": ["9", 0], "refs": ["9", 1]})  # 링크는 그대로 둔다
        self.assertEqual(got, {"text": "${hair}", "seed": 3, "result": ["9", 0], "refs": ["9", 1]})

    def test_errors_become_markers(self):
        for t, want in (("${nope}", "찾을 수 없음"), ("{a|b", "문법 오류")):
            got = self.hooked({"text": t, "seed": ["18", 0], "refs": ""})
            self.assertIn(want, json.loads(got["refs"])["error"])
            with self.assertRaisesRegex(RuntimeError, want):
                node.WakaakaTextSimple().run(t, 1, "", got["refs"])

    def test_wildcard_node(self):
        lock = ids.dump_lock_value({HAIR: "x" * 12}, 3)
        cases = [
            ({"wildcard": HAIR, "seed": ["18", 0], "follow_latest": True, "text": "old", "lock": lock}, {"text": "", "lock": ""}),
            ({"wildcard": HAIR, "seed": ["18", 0], "text": "old", "lock": lock}, {"text": "", "lock": ""}),  # follow_latest 없음 = 켜짐
            ({"wildcard": HAIR, "seed": ["18", 0], "follow_latest": False, "text": "old", "lock": lock}, {"text": "", "lock": lock}),
            ({"wildcard": HAIR, "seed": 1, "follow_latest": ["9", 0], "text": "old", "lock": lock}, {"text": "", "lock": lock}),
            ({"wildcard": ["9", 0], "seed": 1, "follow_latest": True, "text": ["9", 1], "lock": ["9", 2]}, {}),
        ]
        for inputs, changed in cases:
            self.assertEqual(self.hooked(inputs, "WakaakaWildcard"), {**inputs, **changed}, inputs)


class LinkKey(unittest.TestCase):
    def prompt(self, seed=5, cfg=5, text="t"):
        return {
            "1": {"class_type": "SeedNode", "inputs": {"seed": seed}},
            "2": {"class_type": "Math", "inputs": {"a": ["1", 0], "b": cfg}},
            "7": {"class_type": "WakaakaTextSimple", "inputs": {"text": text, "seed": ["2", 0], "result": "", "refs": ""}},
            "8": {"class_type": "CLIPTextEncode", "inputs": {"text": ["7", 0], "steps": 30}},
        }

    def test_same_ancestry_same_key(self):
        k = hook.link_key(self.prompt(), "7")
        self.assertEqual(len(k), 64)
        self.assertEqual(hook.link_key(self.prompt(), 7), k)
        p = self.prompt()
        p["8"]["inputs"]["steps"] = 20  # 아래쪽 노드는 열쇠에 들지 않는다
        p["1"]["is_changed"] = [False]  # ComfyUI가 실행하면서 노드에 붙이는 값
        self.assertEqual(hook.link_key(p, "7"), k)
        for other in (self.prompt(seed=6), self.prompt(cfg=6), self.prompt(text="u")):
            self.assertNotEqual(hook.link_key(other, "7"), k)
        self.assertNotEqual(hook.link_key(self.prompt(), "8"), k)

    def test_survives_comfyui_type_coercion(self):
        # ComfyUI는 검증하면서 값을 선언한 형으로 바꾼다(FLOAT 5 → 5.0, `__value__` 풀기). 훅은 그 전, 실행 함수는 그 뒤의 prompt를 본다
        k = hook.link_key(self.prompt(cfg=5), "7")
        self.assertEqual(hook.link_key(self.prompt(cfg=5.0), "7"), k)
        self.assertEqual(hook.link_key(self.prompt(cfg={"__value__": 5}), "7"), k)
        self.assertNotEqual(hook.link_key(self.prompt(cfg=5.5), "7"), k)
        big = (1 << 64) - 1  # 큰 seed가 float로 뭉개져 서로 같아지면 안 된다
        self.assertNotEqual(hook.link_key(self.prompt(seed=big), "7"), hook.link_key(self.prompt(seed=big - 1), "7"))

    def test_unusable_prompts(self):
        self.assertIsNone(hook.link_key(None, "7"))
        self.assertIsNone(hook.link_key({}, "7"))
        p = self.prompt()
        del p["1"]  # 위쪽 노드가 prompt에 없음
        self.assertIsNone(hook.link_key(p, "7"))
        loop = {"1": {"class_type": "A", "inputs": {"x": ["2", 0]}}, "2": {"class_type": "A", "inputs": {"x": ["1", 0]}}}
        self.assertEqual(len(hook.link_key(loop, "1")), 64)  # 순환이어도 끝난다


class Republish(TextBase):
    """ComfyUI 캐시가 링크 입력 노드를 건너뛰는 큐: 실행 함수가 불리지 않으므로 훅이 기억한 값을 PNG 워크플로와 화면에 써 넣는다."""

    def setUp(self):
        super().setUp()
        self.sent = []
        self.published = Memo()
        self.memo = Memo()
        fill_text = lambda t, s, r: T.fill_text(t, s, r, self.settings, cache=self.cache, userlists=self.users, memo=self.memo)  # noqa: E731
        fill_node = lambda w, s, f, lk: fill.fill(w, s, f, lk, Settings("local", self.srv.url), cache=self.cache, memo=self.memo)  # noqa: E731
        for cls, attrs in ((node.WakaakaText, {"fill_text": fill_text}), (node.WakaakaWildcard, {"fill_node": fill_node})):
            for k, v in {**attrs, "send": lambda *a: self.sent.append(a), "published": self.published}.items():
                setattr(cls, k, staticmethod(v) if callable(v) else v)
                self.addCleanup(setattr, cls, k, None)
        self.fill_text, self.fill_node = fill_text, fill_node
        for w in self.world.docs:
            self.srv.routes[f"/api/w/{w}/meta"] = (200, {"id": w, "name": w, "owner": "me", "version": 2, "hash": self.world.bundle(w)["root"]}, 0)

    def queue(self, seed, widgets=None, text="${hair}, {a|b|c}"):
        """프런트가 보내는 것과 같은 모양: prompt + PNG용 워크플로(위젯 값은 화면에 보이던 것)."""
        tw, ww = widgets or (["", ""], ["", ""])
        return {
            "client_id": "sock",
            "prompt": {
                "18": {"class_type": "SeedNode", "inputs": {"seed": seed}},
                "7": {"class_type": "WakaakaTextSimple", "inputs": {"text": text, "seed": ["18", 0], "result": tw[0], "refs": tw[1]}},
                "6": {"class_type": "WakaakaWildcard", "inputs": {"wildcard": HAIR, "seed": ["18", 0], "follow_latest": True, "text": ww[0], "lock": ww[1]}},
            },
            "extra_data": {"extra_pnginfo": {"workflow": {"nodes": [
                {"id": 7, "type": "WakaakaTextSimple", "widgets_values": [text, 0, "randomize", *tw]},
                {"id": 6, "type": "WakaakaWildcard", "widgets_values": [HAIR, 0, "randomize", True, *ww]},
            ]}}},
        }

    def on_prompt(self, q):
        resolve = lambda t, r: T.resolve_refs(t, r, self.settings, userlists=self.users)  # noqa: E731
        return hook.on_prompt(q, self.fill_node, lambda *a: self.sent.append(a), "tok", self.fill_text, resolve, self.published)

    def execute(self, q, seed):
        """ComfyUI가 두 노드를 실행한다(캐시에 없을 때). hidden PROMPT·EXTRA_PNGINFO는 훅을 거친 것이다."""
        p, png = copy.deepcopy(q["prompt"]), q["extra_data"]["extra_pnginfo"]
        p["18"]["is_changed"] = [False]
        i7, i6 = p["7"]["inputs"], p["6"]["inputs"]
        a = node.WakaakaTextSimple().run(i7["text"], seed, i7["result"], i7["refs"], unique_id="7", extra_pnginfo=png, prompt=p)
        b = node.WakaakaWildcard().run(i6["wildcard"], seed, i6["follow_latest"], i6["text"], i6["lock"], unique_id="6", extra_pnginfo=png, prompt=p)
        return a[0], b[0]

    def widgets(self, q):
        n7, n6 = q["extra_data"]["extra_pnginfo"]["workflow"]["nodes"]
        return n7["widgets_values"][-2:], n6["widgets_values"][-2:]

    def test_a_b_a(self):
        # 1. seed A: 처음이라 기억이 없다. 실행 함수가 채우고 PNG 워크플로·화면에 쓴다
        qa = self.on_prompt(self.queue(11))
        self.assertEqual((self.sent, self.widgets(qa)), ([], (["", ""], ["", ""])))
        ta, wa = self.execute(qa, 11)
        wid_a = self.widgets(qa)
        self.assertEqual((wid_a[0][0], wid_a[1][0]), (ta, wa))
        self.assertEqual(json.loads(wid_a[0][1])["refs"], {"hair": HAIR})
        self.assertEqual(len(self.sent), 2)
        # 2. seed B: 화면에는 A의 값이 있다. 다른 입력이라 기억에 없고, 실행 함수가 B의 값으로 고친다
        qb = self.on_prompt(self.queue(12, wid_a))
        self.assertEqual((len(self.sent), self.widgets(qb)), (2, wid_a))
        tb, wb = self.execute(qb, 12)
        wid_b = self.widgets(qb)
        self.assertEqual((wid_b[0][0], wid_b[1][0]), (tb, wb))
        self.assertNotEqual(wid_b[1][0], wid_a[1][0])  # 두 seed의 결과가 다른 경우를 골랐다
        # 3. 다시 seed A: 화면에는 B의 값. ComfyUI 캐시가 노드를 건너뛴다(실행 함수가 불리지 않는다). 훅이 A의 값을 써 넣는다
        n = len(self.srv.requests)
        self.sent.clear()
        qa2 = self.on_prompt(self.queue(11, wid_b))
        self.assertEqual(self.widgets(qa2), wid_a)
        self.assertEqual(qa2["prompt"], qa["prompt"])  # 실행 입력(캐시 열쇠)이 1번과 같다
        self.assertEqual(sorted(self.sent), sorted([
            ("wakaaka.text", {"node": "7", "result": ta, "refs": wid_a[0][1], "source": "local"}, "sock"),
            ("wakaaka.fill", {"node": "6", "text": wa, "lock": wid_a[1][1], "source": "local"}, "sock"),
        ]))
        self.assertEqual(len(self.srv.requests), n)  # 서버를 부르지 않는다
        # ComfyUI 캐시가 비워져 실행되더라도 전개 기억에서 같은 값이 나온다(서버를 부르지 않는다)
        self.assertEqual(self.execute(qa2, 11), (ta, wa))
        self.assertEqual((self.widgets(qa2), len(self.srv.requests)), (wid_a, n))

    def test_hook_filled_nodes_are_not_remembered(self):
        q = self.queue(11)
        q["prompt"]["7"]["inputs"]["seed"] = 11  # 값으로 들어온 노드는 훅이 채운다(전과 같다)
        q = self.on_prompt(q)
        self.assertEqual(json.loads(q["prompt"]["7"]["inputs"]["refs"])["run"], "tok")
        self.assertEqual(len(self.published), 0)
        out = node.WakaakaTextSimple().run("x", 11, q["prompt"]["7"]["inputs"]["result"], json.dumps({"refs": {}, "lock": {}, "run": node.RUN_TOKEN}), prompt=q["prompt"])
        self.assertEqual((out[0], len(self.published)), (q["prompt"]["7"]["inputs"]["result"], 0))


class Fingerprint(unittest.TestCase):
    def test_is_changed_is_the_settings_fingerprint(self):
        for cls in (node.WakaakaWildcard, node.WakaakaText, node.WakaakaTextSimple):
            self.assertEqual(cls.IS_CHANGED(seed=1, lock="", refs=""), "")  # 붙이지 않았으면(테스트) 빈 글자
        state = {"v": "local|http://a|me"}
        node.WakaakaWildcard.fingerprint = node.WakaakaText.fingerprint = staticmethod(lambda: state["v"])
        try:
            for cls in (node.WakaakaWildcard, node.WakaakaText, node.WakaakaTextSimple):
                a = cls.IS_CHANGED(text="t", refs=json.dumps({"run": node.RUN_TOKEN}))
                self.assertEqual((a, cls.IS_CHANGED()), ("local|http://a|me", a))  # 입력과 상관없이 같다(NaN이 아니다)
            state["v"] = "server|http://a|me"
            self.assertEqual(node.WakaakaTextSimple.IS_CHANGED(), "server|http://a|me")  # 설정을 바꾸면 달라진다
            node.WakaakaText.fingerprint = staticmethod(lambda: 1 / 0)
            self.assertEqual(node.WakaakaText.IS_CHANGED(), "")  # 설정을 읽지 못해도 실행을 막지 않는다
        finally:
            node.WakaakaWildcard.fingerprint = node.WakaakaText.fingerprint = None

    def test_hidden_prompt_input(self):
        for cls in (node.WakaakaWildcard, node.WakaakaText, node.WakaakaTextSimple):
            self.assertEqual(cls.INPUT_TYPES()["hidden"], {"unique_id": "UNIQUE_ID", "extra_pnginfo": "EXTRA_PNGINFO", "prompt": "PROMPT"})


if __name__ == "__main__":
    unittest.main()
