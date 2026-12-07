import base64
import uuid

import pytest

from pga import memos


@pytest.fixture(autouse=True)
def _dir(tmp_path, monkeypatch):
    monkeypatch.setattr(memos, "MEMO_DIR", tmp_path)


def test_memo_roundtrip_conflict_and_trash():
    u = uuid.uuid4()
    m = memos.create(u)
    assert m["rev"] == 1 and m["text"] == ""
    r = memos.write(u, m["id"], "第一段\n\n[[ref:conv:abc|聊天]]\n", 1)
    assert memos.listing(u)[0]["title"] == "第一段"
    with pytest.raises(memos.MemoConflict):
        memos.write(u, m["id"], "x", 1)
    assert r["rev"] == 2
    memos.delete(u, m["id"])
    assert memos.listing(u) == []
    assert list((memos.MEMO_DIR / str(u) / ".trash").iterdir())


def test_images_and_bad_ids():
    u = uuid.uuid4()
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n").decode()
    name = memos.save_image(u, png)
    assert memos.image_path(u, name).read_bytes().startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        memos.save_image(u, "data:text/html;base64,AAAA")
    with pytest.raises(FileNotFoundError):
        memos.image_path(u, "../../etc/passwd")
    with pytest.raises(ValueError):
        memos.read(u, "../x")


def test_memo_http_routes(session_factory, policy, provider, backend):
    from fastapi.testclient import TestClient
    from pga.api.app import create_app
    from pga.runtime import Runtime
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        uid = c.post("/v1/users", json={"locale": "zh-CN"}).json()["id"]
        r = c.post(f"/v1/users/{uid}/memos")
        assert r.status_code == 200, r.text
        mid = r.json()["id"]
        assert c.put(f"/v1/users/{uid}/memos/{mid}", json={"text": "hi", "rev": 1}).json()["rev"] == 2
        assert c.get(f"/v1/users/{uid}/memos").json()["memos"][0]["id"] == mid
        assert c.get(f"/v1/users/{uid}/memos/zzzzzz").status_code == 404


def test_memo_suggest_l1_retrieval(session_factory, policy, provider, backend):
    from fastapi.testclient import TestClient
    from pga.api.app import create_app
    from pga.db.models import AgentRun, Body, User
    from pga.db.types import Origin, utcnow
    from pga.runtime import Runtime

    app = create_app(
        session_factory=session_factory,
        runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend),
    )
    with TestClient(app) as c:
        uid = c.post("/v1/users", json={"locale": "zh-CN"}).json()["id"]
        with session_factory() as s:
            u = s.get(User, uuid.UUID(uid))
            u.preferences = {
                "chat_titles": {
                    "chat:linux-setup": "PGA Linux 版本部署与启动",
                    "chat:resume-1": "秋招算法岗简历修改",
                },
                "projects": {
                    "mine": ["PGA", "简历投递"],
                    "list": ["PGA", "简历投递"],
                    "of": {
                        "chat:linux-setup": "PGA",
                        "chat:resume-1": "简历投递",
                    },
                    "about": {
                        "PGA": "PGA agent workbench",
                        "简历投递": "秋招投递与简历准备",
                    },
                },
                "project_shared": {
                    "简历投递": {
                        "resources": "目前申请要求文件包含成绩单、推荐信与英文简历",
                    }
                },
            }
            now = utcnow()
            s.add(AgentRun(
                user_id=u.id, workflow="ask", pattern="single", step="run", agent="claude", adapter="x", status="SUCCEEDED",
                prompt="帮我排查 pga linux 版本的启用步骤",
                output='{"answer": "在 Linux 上运行 install-linux.sh 启动服务"}',
                data={"conversation": "chat:linux-setup"},
                started_at=now,
            ))
            s.add(AgentRun(
                user_id=u.id, workflow="ask", pattern="single", step="run", agent="claude", adapter="x", status="SUCCEEDED",
                prompt="秋招简历怎么突出项目亮点",
                output='{"answer": "把量化指标放到简历第一条"}',
                data={"conversation": "chat:resume-1"},
                started_at=now,
            ))
            s.add(Body(
                user_id=u.id, kind="database", title="2026 申请要求清单", title_en="2026 申请要求清单",
                description="申请要求文件清单：成绩单、两封推荐信、个人陈述与简历。",
                description_en="申请要求文件清单：成绩单、两封推荐信、个人陈述与简历。",
                origin=Origin.USER, compiled_at=now, data={"source": "upload"},
            ))
            s.commit()

        r1 = c.post(f"/v1/users/{uid}/memo-suggest", json={"query": "4. pga linux版本的启用", "open_keys": ["chat:linux-setup"]})
        assert r1.status_code == 200, r1.text
        items1 = r1.json()["items"]
        assert items1[0]["kind"] == "conv" and items1[0]["key"] == "chat:linux-setup"
        assert items1[0]["open"] is True
        assert any(it["kind"] == "mgr" and it["project"] == "PGA" for it in items1)

        r2 = c.post(f"/v1/users/{uid}/memo-suggest", json={"query": "2. 查看目前的申请要求的文件"})
        assert r2.status_code == 200, r2.text
        items2 = r2.json()["items"]
        assert any(it["kind"] == "doc" and "申请要求" in it["title"] for it in items2)
        assert any(it["kind"] == "mgr" and it["project"] == "简历投递" for it in items2)
