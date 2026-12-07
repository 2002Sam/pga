"""上下文折叠 (pga.fold): the older part of a long conversation, folded by topic instead of cut off."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from pga.db.models import AgentRun, WorldNode
from pga.fold import earlier, fold_turns


def turns(pairs):
    out = []
    for q, a in pairs:
        out += [{"role": "user", "text": q}, {"role": "assistant", "text": a}]
    return out


PAIRS = [("帮我改论文引言的第一段", "改好了：引言第一段现在先讲问题。"), ("引言再短一点", "缩到了三句。"),
         ("换个话题：周末去杭州玩什么", "西湖、灵隐寺。"), ("杭州住哪里方便", "住湖滨。"),
         ("PGA 的台面怎么拆模块", "拆成 layout 和 render。"), ("render 再拆细", "拆成三块。"),
         ("最近一问 1", "答 1"), ("最近一问 2", "答 2")]
SEGS = [{"from": 1, "to": 2, "title": "论文引言"}, {"from": 3, "to": 4, "title": "杭州周末"}, {"from": 5, "to": 8, "title": "PGA 台面"}]


def test_far_topics_fold_and_the_one_you_come_back_to_unfolds():
    t = fold_turns(turns(PAIRS), SEGS, "回到论文引言：第二段也按第一段的方式改", recent=2)
    assert t.startswith("<earlier_in_this_conversation")
    intro = t.split("[1–2]")[1].split("[3–4]")[0]
    assert "shown in full" in intro and "缩到了三句" in intro                      # the question comes back to it
    trip = t.split("[3–4]")[1].split("[5–6]")[0]
    assert "(folded)" in trip and "杭州住哪里方便" in trip and "住湖滨" in trip          # what was asked and where it got to
    assert "最近一问" not in t                                                     # the recent turns go as messages already


def test_short_conversations_need_no_folding_and_no_segments_means_one():
    assert fold_turns(turns(PAIRS[:2]), SEGS, "x", recent=6) == ""
    t = fold_turns(turns(PAIRS), [], "完全无关的问题", recent=6)
    assert "[1–2] earlier (folded)" in t


def test_an_ask_in_a_long_chat_gets_its_older_part_folded(rt, user):
    t0 = datetime(2026, 10, 2, tzinfo=timezone.utc)
    for i, (q, a) in enumerate(PAIRS):
        rt.session.add(AgentRun(user_id=user.id, workflow="ask", pattern="single", step="answer", agent="deepseek", adapter="llm",
                                status="succeeded", prompt=q, output=json.dumps({"answer": a}), started_at=t0 + timedelta(minutes=i),
                                finished_at=t0 + timedelta(minutes=i), data={"conversation": "chat:long", "agent": "deepseek"}))
    root = WorldNode(user_id=user.id, depth=0, kind="root", title="世界", data={})
    rt.session.add(root); rt.session.flush()
    rt.session.add(WorldNode(user_id=user.id, parent_id=root.id, depth=1, kind="leaf", title="长对话", ref="chat:long",
                             data={"segments": {"sig": "old", "list": SEGS}}))
    rt.session.flush()
    t = earlier(rt, user, "chat:long", "杭州周末还有什么好吃的", recent=4)
    assert "[3–4] 杭州周末 (shown in full" in t and "[1–2] 论文引言 (folded)" in t
    assert earlier(rt, user, "chat:long", "x", recent=8) == "" and earlier(rt, user, "c:imported", "x") == ""


def test_handoff_is_byte_bounded_and_favors_recency_without_modifying_the_transcript():
    from pga.fold import HANDOFF_BYTES, compact_history
    history = turns([(f"目标-{i} " + "计划" * 3500, "验证" * 3500 + f" 结论-{i}") for i in range(100)])
    history[87]["text"] = "核对账单 发票编号 INVOICE_137"
    old, recent = compact_history(history, "核对账单 发票编号")
    packed = old + "\n" + "\n".join(f"{row['role'].title()}: {row['text']}" for row in recent)
    assert len(packed.encode()) <= HANDOFF_BYTES
    assert "目标-0" in old and "INVOICE_137" in old
    assert recent[-1]["text"].endswith("结论-99") and recent[0]["text"].startswith("目标-94")
    assert len(recent[-1]["text"]) > 3 * len(recent[1]["text"])
    assert len(history[-1]["text"]) > len(recent[-1]["text"])


def test_handoff_leaves_short_history_exact_and_spends_spare_space_on_long_latest_answer():
    from pga.fold import HANDOFF_BYTES, compact_history
    short = turns([("question", "answer\n  formatted")])
    assert compact_history(short, "next") == ("", short)
    big = turns([("question", "begin " + "字" * 40_000 + " end")])
    old, recent = compact_history(big, "next")
    assert not old and 20_000 <= len(recent[-1]["text"].encode()) < HANDOFF_BYTES
    assert recent[-1]["text"].startswith("begin") and recent[-1]["text"].endswith("end")


def test_model_summary_keeps_long_message_middle_and_reuses_unchanged_prefix(rt, user):
    from functools import partial
    from pga.fold import compact_history, HANDOFF_BYTES
    from pga.history_summary import summarize

    calls = []
    def model(system, messages):
        data = json.loads(messages[0]["content"])
        calls.append(data)
        memo = data["prior_handoff"]
        if "验收日改为周五" in data["transcript"]:
            memo = "周五验收，负责人待定"
        return json.dumps({"summary": memo or "验收准备中"})

    rt.provider.handler = model
    summarize_chat = partial(summarize, rt, user.id, "chat:test-summary")
    rows = turns([("日程？", "甲" * 25000 + "验收日改为周五" + "乙" * 25000)])
    old, recent = compact_history(rows, "继续", summarize=summarize_chat)
    assert "周五验收" in old and "验收日改为周五" not in recent[-1]["text"]
    assert len(old.encode()) + sum(len(row["text"].encode()) + 12 for row in recent) <= HANDOFF_BYTES
    assert len(calls) > 1 and all(len(item["transcript"].encode()) <= 48 * 1024 for item in calls)
    count = len(calls)
    assert compact_history(rows, "另一个问题", summarize=summarize_chat) == (old, recent)
    assert len(calls) == count
    assert compact_history(turns([("近况？", "好")]), "继续", summarize=summarize_chat)[0] == ""
    assert len(calls) == count


def test_model_summary_updates_cached_prefix_only_and_isolates_edits_and_other_chats(rt, user):
    from pga.history_summary import summarize

    calls = []
    def model(system, messages):
        data = json.loads(messages[0]["content"])
        calls.append(data)
        return json.dumps({"summary": "已总结"})

    rt.provider.handler = model
    rows = turns([("第一项", "确认")])
    summarize(rt, user.id, "chat:first", rows)
    summarize(rt, user.id, "chat:first", rows + turns([("第二项", "待定")]))
    assert len(calls) == 2 and calls[-1]["prior_handoff"] == "已总结"
    assert "第一项" not in calls[-1]["transcript"] and "第二项" in calls[-1]["transcript"]
    summarize(rt, user.id, "chat:first", turns([("改写第一项", "确认")]))
    assert not calls[-1]["prior_handoff"] and "改写第一项" in calls[-1]["transcript"]
    summarize(rt, user.id, "chat:other", rows)
    assert len(calls) == 4 and not calls[-1]["prior_handoff"]


def test_failed_model_summary_uses_excerpts_and_retries(rt, user):
    from functools import partial
    from pga.fold import compact_history
    from pga.history_summary import summarize

    rows = turns([(f"话题{i}", f"决定{i}") for i in range(9)])
    method = partial(summarize, rt, user.id, "chat:retry")
    rt.provider.handler = lambda *_: "暂时不可用"
    assert compact_history(rows, "继续", summarize=method) == compact_history(rows, "继续")
    rt.provider.handler = lambda *_: '{"summary":"已保留早期决定"}'
    summary, recent = compact_history(rows, "继续", summarize=method)
    assert "已保留早期决定" in summary and recent == rows[-12:]


def test_compaction_still_succeeds_when_summary_service_is_offline(rt, user):
    from functools import partial
    from pga.fold import compact_history
    from pga.history_summary import summarize

    def offline(*_):
        raise TimeoutError("offline")

    rt.provider.handler = offline
    rows = turns([(f"q{i}", f"a{i}") for i in range(7)])
    assert compact_history(rows, "next", summarize=partial(summarize, rt, user.id, "offline")) == compact_history(rows, "next")
