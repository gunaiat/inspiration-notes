"""End-to-end practice and retry tests using private accounts with a fake model."""

from contextlib import closing
import json

import pytest

from app import bailian
from app.database import connect

ALICE = {"X-Expected-Account": "alice@example.com", "X-Expected-Model-Version": "0"}
BOB = {**ALICE, "X-Expected-Account": "bob@example.com"}
API = "/api/practice"
EXAMPLES = [
    {"source": 1, "kind": "single", "question": "哪个命令提交修改？", "options": ["git add", "git commit"],
     "answer": "B", "explanation": "git commit 提交已暂存的修改。"},
    {"source": 1, "kind": "multiple", "question": "选择只读命令。", "options": ["git log", "git add", "git diff"],
     "answer": "C,A", "explanation": "git log 和 git diff 不改变文件。"},
    {"source": 1, "kind": "judge", "question": "允许直接推送到主分支。", "answer": "错误", "explanation": "必须先审核。"},
    {"source": 1, "kind": "blank", "question": "提交暂存区使用 git ____。", "answer": "commit", "explanation": "提交命令。"},
    {"source": 1, "kind": "short", "question": "如何提交审核？", "answer": "新建分支，提交代码，发起审核。",
     "keywords": ["分支", "提交", "审核"], "explanation": "使用独立分支。"},
]


@pytest.fixture
def provider(monkeypatch):
    items = [item.copy() for item in EXAMPLES]

    async def generate(*args):
        yield {"type": "delta", "text": json.dumps(items)}
        yield {"type": "done", "usage": {"prompt_tokens": 22, "completion_tokens": 42, "total_tokens": 64}}

    monkeypatch.setenv("DASHSCOPE_API_KEY", "mock-practice")
    monkeypatch.setenv("INSPIRATION_AI_MODEL", "practice-test")
    monkeypatch.setattr(bailian, "_completion", generate)
    return items


def note(client, title="Git 课程"):
    return client.post("/api/notes", headers=ALICE, json={"title": title, "content": "Git 提交前先创建分支。"}).json()


def remove_note(client, item):
    assert client.delete("/api/notes/" + item["id"], headers=ALICE,
                         params={"expected_updated_at": item["updated_at"]}).status_code == 204


def request(notes, **changes):
    return {"note_ids": [n["id"] for n in notes], "difficulty": "standard", "count": 5,
            "kinds": [item["kind"] for item in EXAMPLES], **changes}


def create(client, data):
    response = client.post(API, headers=ALICE, json=data)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    assert "keywords" not in response.text and "answer" not in response.text and "explanation" not in response.text
    return response.json()


def submit(client, paper, responses, headers=ALICE):
    answers = [dict(id=q["id"], version=q["version"], answer=answer)
               for q, answer in zip(paper["questions"], responses, strict=True)]
    return client.post(API + "/submit", headers=headers, json={"paper_id": paper.get("id"), "answers": answers})


def test_grade_all_types_and_retry_mistakes_without_second_generation(clients, provider):
    alice = clients[0]
    part = note(alice)
    course = alice.post("/api/courses", headers=ALICE, json={"note_ids": [part["id"]], "title": "入门"}).json()
    paper = create(alice, request([], course_id=course["id"], expected_sources=course["sources_version"]))
    results = submit(alice, paper, ["A", "CA", "错误", " Ｃommit ", "新建分支，提交修改"]).json()
    assert [x["correct"] for x in results] == [False, True, True, False, True]
    assert results[1]["answer"] == "AC" and results[0]["note_id"] == part["id"]
    assert results[0]["explanation"] == EXAMPLES[0]["explanation"]
    assert submit(alice, paper, ["B", "AC", "错误", "commit", "提交审核"]).status_code == 409
    mistakes = alice.get(API + "/mistakes", headers=ALICE).json()
    assert mistakes["total"] == 2
    assert alice.get(API + "/mistakes?kind=single", headers=ALICE).json()["total"] == 1
    corrected = submit(alice, mistakes, ["B", "ｃｏｍｍｉｔ"])
    assert corrected.status_code == 200, corrected.text
    assert all(r["correct"] for r in corrected.json())
    assert submit(alice, mistakes, ["A", "git"]).status_code == 409
    assert alice.get(API + "/mistakes", headers=ALICE).json()["total"] == 0
    history = alice.get(API, headers=ALICE).json()
    assert len(history["papers"]) == 1 and len(history["runs"]) == 2
    assert history["papers"][0]["model"] == "practice-test"
    assert history["runs"][0]["retry"] == 1 and history["runs"][1]["correct"] == 3
    path = API + "/runs/" + history["runs"][1]["id"]
    assert alice.get(path, headers=ALICE).json()[0]["response"] == "A"
    again = alice.get(API + "/" + paper["id"], headers=ALICE).json()
    assert submit(alice, again, ["B", "A", "", "commit", "分支"]).status_code == 200
    assert alice.get(API + "/mistakes", headers=ALICE).json()["total"] == 3
    assert alice.get("/api/ai/status").json()["calls"] == 1


def test_quiz_is_private_and_deletions_follow_note_even_in_mixed_history(clients, provider):
    alice, bob, guest = clients
    assert guest.get(API, headers=ALICE).status_code == 401
    assert bob.get(API, headers=ALICE).status_code == 409
    assert alice.get(API, headers={**ALICE, "Origin": "https://attacker.example"}).status_code == 403
    first, second = note(alice, "课程一"), note(alice, "课程二")
    provider[0]["source"] = 2
    data = request([first, second])
    assert bob.post(API, json=data, headers=BOB).status_code == 404
    paper = create(alice, data)
    path = API + "/" + paper["id"]
    assert submit(alice, paper, [""] * 5).status_code == 200
    run = API + "/runs/" + alice.get(API, headers=ALICE).json()["runs"][0]["id"]
    assert bob.get(path, headers=BOB).status_code == bob.get(run, headers=BOB).status_code == 404
    assert bob.delete(path, headers=BOB).status_code == 404
    assert submit(bob, paper, ["B"] * 5, BOB).status_code == 404
    assert bob.get(API + "/mistakes", headers=BOB).json()["questions"] == []
    remove_note(alice, first)
    assert len(alice.get(run, headers=ALICE).json()) == 1
    assert alice.get(path, headers=ALICE).json()["questions"][0]["note_id"] == second["id"]
    assert alice.get(API + "/mistakes", headers=ALICE).json()["total"] == 1
    assert submit(alice, paper, ["A"] * 5).status_code == 409
    remove_note(alice, second)
    assert alice.get(API, headers=ALICE).json() == {"papers": [], "runs": []}
    with closing(connect()) as db:
        for table in ("practice_papers", "practice_runs", "practice_questions", "practice_answers"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()


def test_paper_removal_and_forged_retries(clients, provider):
    alice = clients[0]
    part = note(alice)
    paper = create(alice, request([part]))
    assert submit(alice, {"questions": paper["questions"][:1]}, ["B"]).status_code == 409
    assert submit(alice, {**paper, "questions": paper["questions"][:1]}, ["A"]).status_code == 409
    assert submit(alice, paper, ["A"] * 5).status_code == 200
    assert alice.delete(API + "/" + paper["id"], headers=ALICE).status_code == 204
    assert alice.get(API, headers=ALICE).json() == {"papers": [], "runs": []}
    assert alice.get(API + "/mistakes", headers=ALICE).json()["total"] == 0
    assert alice.get("/api/notes/" + part["id"], headers=ALICE).status_code == 200


def test_invalid_generation_is_atomic_and_invalid_input_is_free(clients, provider):
    alice = clients[0]
    data = request([note(alice)])
    for changes in [{"kinds": []}, {"difficulty": "secret"}, {"count": 4}, {"kinds": ["judge", "judge"]}]:
        response = alice.post(API, json={**data, **changes}, headers=ALICE)
        assert response.status_code == 422 and "secret" not in response.text
    assert alice.get("/api/ai/status").json()["calls"] == 0
    for index, changes in [(0, {"answer": "Z"}), (1, {"answer": "A"}), (2, {"answer": "maybe"}),
                           (3, {"question": EXAMPLES[0]["question"]}), (4, {"keywords": ["extra", "审核"]})]:
        provider[index] = {**EXAMPLES[index], **changes}
        assert alice.post(API, json=data, headers=ALICE).status_code == 502
        provider[index] = EXAMPLES[index]
    assert alice.get(API, headers=ALICE).json()["papers"] == []
