"""on-prompt 훅: 큐에 들어온 prompt에서 와카아카 노드를 찾아 채운다 (DESIGN 8절).

`Wakaaka Wildcard`는 text와 lock을, `Wakaaka Text`와 `Wakaaka Text (Simple)`은 result와 refs를 채운다.
두 텍스트 노드는 위젯 이름·순서가 같아 한 경로로 채운다(Simple은 화면에서 result·refs를 숨길 뿐이다).

채운 값은 세 곳에 쓴다.
1. `prompt[노드].inputs`: 실행 입력. lock에는 이번 프로세스의 표시(`run`)를 더해, 실행할 때 훅이 채운 값인지 안다.
   채우지 못하면 lock 자리에 `{"error": 메시지}`를 넣어 실행 때 그 오류를 낸다.
2. `extra_data.extra_pnginfo.workflow`: PNG에 저장되는 워크플로의 위젯 값.
3. `send_sync`: 큐에 넣은 브라우저의 위젯.

wildcard·seed·follow_latest·lock(Text는 text·seed·refs) 중 하나라도 링크로 들어오면 훅은 값을 모르므로 전개하지 않고, 실행할 때 채운다(node.py).
그 노드에는 훅이 두 가지를 한다(DESIGN 8절 "같은 입력이면 다시 받지 않는다").
- 실행 입력을 고정한다(`pin_*`): 결과 칸을 비우고 refs는 이름 → ID 표만 남긴다. 화면 갱신으로 ComfyUI 캐시 열쇠가 바뀌지 않게 한다.
- 같은 입력(`link_key`)으로 실행 때 채운 값을 기억하고 있으면 PNG 워크플로와 화면에 다시 써 넣는다.
  ComfyUI 캐시가 그 노드를 건너뛰면 실행 함수가 불리지 않기 때문이다.
"""

import hashlib
import json
import logging

from .fill import FillError
from .ids import dump_lock_value
from .text import dump_refs_value, refs_only

NODE_TYPE = "WakaakaWildcard"
EVENT = "wakaaka.fill"
FILL_INPUTS = ("wildcard", "seed", "follow_latest", "lock")
TEXT_TYPE = "WakaakaText"
TEXT_SIMPLE_TYPE = "WakaakaTextSimple"
TEXT_TYPES = (TEXT_TYPE, TEXT_SIMPLE_TYPE)
TEXT_EVENT = "wakaaka.text"
TEXT_INPUTS = ("text", "seed", "refs")

log = logging.getLogger("wakaaka")


def is_link(v):
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], int)


def error_value(message):
    return json.dumps({"error": message}, ensure_ascii=False)


def on_prompt(json_data, fill_node, send, run_token, fill_text=None, resolve_refs=None, published=None):
    """fill_node(wildcard, seed, follow_latest, lock) → fill.Result, fill_text(text, seed, refs) → text.TextResult, send(event, data, sid).

    resolve_refs(text, refs) → 이름 → ID 표만 든 refs 값(text.resolve_refs). published는 실행 때 채운 값의 기억(memo.Memo).
    """
    if not isinstance(json_data, dict) or not isinstance(json_data.get("prompt"), dict):
        return json_data
    sid = json_data.get("client_id") or None
    workflow = _get(json_data, "extra_data", "extra_pnginfo", "workflow")
    linked = []  # 링크 입력이라 실행할 때 채울 노드
    for nid, node in json_data["prompt"].items():
        if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
            continue
        if node.get("class_type") in TEXT_TYPES and fill_text is not None:
            if _text_node(nid, node["inputs"], fill_text, workflow, send, sid, run_token, resolve_refs):
                linked.append(nid)
            continue
        if node.get("class_type") != NODE_TYPE:
            continue
        inputs = node["inputs"]
        if any(is_link(inputs.get(k)) for k in FILL_INPUTS):
            pin_wildcard(inputs)
            linked.append(nid)
            continue
        try:
            r = fill_node(inputs.get("wildcard"), inputs.get("seed"), inputs.get("follow_latest") is not False, inputs.get("lock", ""))
        except FillError as e:
            inputs["lock"] = error_value(str(e))
            continue
        except Exception as e:  # 훅의 예외는 ComfyUI가 삼키므로 여기서 노드 오류로 바꾼다
            log.exception("[wakaaka] fill failed for node %s", nid)
            inputs["lock"] = error_value(f"내부 오류: {type(e).__name__}: {e}")
            continue
        publish(nid, r, inputs, workflow, send, sid, run_token)
    # 모든 노드를 채우고 고정한 뒤에 본다: 열쇠에 위쪽 노드의 입력이 들어가기 때문이다
    if published is not None:
        for nid in linked:
            republish(json_data["prompt"], nid, published, workflow, send, sid)
    return json_data


def pin_wildcard(inputs):
    """링크 입력인 Wakaaka Wildcard의 실행 입력을 고정한다. 결과 칸은 실행 때 쓰지 않으므로 비우고,
    lock은 follow_latest가 켜져 있으면 쓰지 않으므로 비운다(꺼져 있거나 링크면 고정할 lock이라 그대로 둔다)."""
    if not is_link(inputs.get("text")):
        inputs["text"] = ""
    follow = inputs.get("follow_latest")
    if not is_link(inputs.get("lock")) and not is_link(follow) and follow is not False:
        inputs["lock"] = ""


def pin_text(nid, inputs, resolve_refs):
    """링크 입력인 텍스트 노드의 실행 입력을 고정한다. 결과 칸은 비우고 refs는 이름 → ID 표만 남긴다.
    text가 값이면 여기서 이름을 해석해 표를 채운다(처음 해석된 이름 때문에 다음 큐의 캐시 열쇠가 바뀌지 않게)."""
    if not is_link(inputs.get("result")):
        inputs["result"] = ""
    refs = inputs.get("refs", "")
    if is_link(refs):
        return
    if resolve_refs is None or is_link(inputs.get("text")):
        inputs["refs"] = refs_only(refs)
        return
    try:
        inputs["refs"] = resolve_refs(inputs.get("text"), refs)
    except FillError as e:
        inputs["refs"] = error_value(str(e))
    except Exception as e:  # 훅의 예외는 ComfyUI가 삼키므로 여기서 노드 오류로 바꾼다
        log.exception("[wakaaka] name resolution failed for text node %s", nid)
        inputs["refs"] = error_value(f"내부 오류: {type(e).__name__}: {e}")


def _scalar(v):
    """ComfyUI는 검증하면서 입력 값을 선언한 형으로 바꾼다(5 → 5.0, `__value__` 풀기). 그 전후에 같은 글자가 되게 한다."""
    if isinstance(v, dict) and "__value__" in v:
        v = v["__value__"]
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return v


def link_key(prompt, nid):
    """링크 입력 노드의 "같은 입력" 열쇠: 이 노드와 위쪽 노드들의 종류와 입력(고정한 뒤의 것). 만들 수 없으면 None.

    훅은 큐에 들어온 prompt로, 실행 함수는 hidden `PROMPT`로 같은 값을 얻는다. ComfyUI 캐시 열쇠와 같은 것을 본다
    (위쪽 노드의 IS_CHANGED는 빼고: 그것이 바뀌면 이 노드가 다시 실행되어 새 값을 기억한다).
    """
    if not isinstance(prompt, dict):
        return None
    seen, todo = {}, [str(nid)]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        node = prompt.get(n)
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            return None
        seen[n] = [node.get("class_type"), {k: v if is_link(v) else _scalar(v) for k, v in inputs.items()}]
        todo.extend(v[0] for v in inputs.values() if is_link(v))
    try:
        raw = json.dumps([str(nid), seen], sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()


def remember(published, prompt, nid, event, names, text, value, source):
    """실행할 때 채운 값을 기억한다(publish, publish_text가 부른다)."""
    key = link_key(prompt, nid) if published is not None else None
    if key is not None:
        published.put(key, (event, names, text, value, source))


def republish(prompt, nid, published, workflow, send, sid):
    """같은 입력으로 실행 때 채운 값이 있으면 PNG 워크플로와 화면에 다시 써 넣는다."""
    key = link_key(prompt, nid)
    hit = published.get(key) if key is not None else None
    if hit is None:
        return False
    event, names, text, value, source = hit
    if isinstance(workflow, dict):
        set_widgets(workflow, nid, text, value, TEXT_TYPES if event == TEXT_EVENT else NODE_TYPE, names)
    if send is not None:
        send(event, {"node": str(nid), names[0]: text, names[1]: value, "source": source}, sid)
    return True


def _text_node(nid, inputs, fill_text, workflow, send, sid, run_token, resolve_refs=None):
    """채웠으면(또는 오류를 적었으면) False, 링크 입력이라 실행할 때 채울 노드면 True."""
    if any(is_link(inputs.get(k)) for k in TEXT_INPUTS):
        pin_text(nid, inputs, resolve_refs)
        return True
    try:
        r = fill_text(inputs.get("text"), inputs.get("seed"), inputs.get("refs", ""))
    except FillError as e:
        inputs["refs"] = error_value(str(e))
        return False
    except Exception as e:  # 훅의 예외는 ComfyUI가 삼키므로 여기서 노드 오류로 바꾼다
        log.exception("[wakaaka] fill failed for text node %s", nid)
        inputs["refs"] = error_value(f"내부 오류: {type(e).__name__}: {e}")
        return False
    publish_text(nid, r, inputs, workflow, send, sid, run_token)
    return False


def publish_text(nid, r, inputs, workflow, send, sid, run_token, published=None, prompt=None):
    """published와 prompt를 주면(실행할 때 채우는 경우) 같은 입력을 다시 볼 때 쓰도록 기억한다."""
    value = dump_refs_value(r.refs, r.lock)
    remember(published, prompt, nid, TEXT_EVENT, ("result", "refs"), r.text, value, r.source)
    if inputs is not None:
        inputs["result"] = r.text
        inputs["refs"] = dump_refs_value(r.refs, r.lock, run=run_token)
    if isinstance(workflow, dict):
        set_widgets(workflow, nid, r.text, value, TEXT_TYPES, ("result", "refs"))
    if send is not None:
        send(TEXT_EVENT, {"node": str(nid), "result": r.text, "refs": value, "source": r.source}, sid)


def publish(nid, r, inputs, workflow, send, sid, run_token, published=None, prompt=None):
    """published와 prompt를 주면(실행할 때 채우는 경우) 같은 입력을 다시 볼 때 쓰도록 기억한다."""
    value = dump_lock_value(r.lock, r.version)
    remember(published, prompt, nid, EVENT, ("text", "lock"), r.text, value, r.source)
    if inputs is not None:
        inputs["text"] = r.text
        inputs["lock"] = dump_lock_value(r.lock, r.version, run=run_token)
    if isinstance(workflow, dict):
        set_widgets(workflow, nid, r.text, value)
    if send is not None:
        send(EVENT, {"node": str(nid), "text": r.text, "lock": value, "source": r.source}, sid)


def find_workflow_node(workflow, exec_id, node_type=NODE_TYPE):
    """실행 ID(서브그래프 안이면 `바깥:안`)로 워크플로 JSON의 노드를 찾는다.

    서브그래프 안 노드는 정의(definitions.subgraphs)에 있고 같은 서브그래프의 인스턴스끼리 공유한다.
    node_type은 종류 이름 하나 또는 그 튜플이다.
    """
    types = (node_type,) if isinstance(node_type, str) else tuple(node_type)
    subgraphs = {}
    defs = workflow.get("definitions")
    if isinstance(defs, dict) and isinstance(defs.get("subgraphs"), list):
        subgraphs = {sg.get("id"): sg for sg in defs["subgraphs"] if isinstance(sg, dict)}
    graph, node = workflow, None
    parts = str(exec_id).split(":")
    for i, part in enumerate(parts):
        nodes = graph.get("nodes") if isinstance(graph, dict) else None
        if not isinstance(nodes, list):
            return None
        node = next((n for n in nodes if isinstance(n, dict) and str(n.get("id")) == part), None)
        if node is None:
            return None
        if i < len(parts) - 1:
            graph = subgraphs.get(node.get("type"))
    return node if node.get("type") in types else None


def set_widgets(workflow, exec_id, text, lock_value, node_type=NODE_TYPE, names=("text", "lock")):
    """위젯 순서는 wildcard, seed, (seed 제어), follow_latest, text, lock. text와 lock이 맨 끝 둘이다.
    Text 노드(Simple 포함)는 text, seed, (seed 제어), result, refs라서 result와 refs가 맨 끝 둘이다(names로 이름을 준다).

    프론트 1.57은 목록(`widgets_values`)과 이름별(`widgets_values_named`)을 함께 저장하므로 둘 다 고친다.
    """
    node = find_workflow_node(workflow, exec_id, node_type)
    if node is None:
        return False
    done = False
    wv = node.get("widgets_values")
    if isinstance(wv, list) and len(wv) >= 2:
        wv[-2], wv[-1] = text, lock_value
        done = True
    elif isinstance(wv, dict):
        wv[names[0]], wv[names[1]] = text, lock_value
        done = True
    named = node.get("widgets_values_named")
    if isinstance(named, dict):
        named[names[0]], named[names[1]] = text, lock_value
        done = True
    return done


def _get(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d
