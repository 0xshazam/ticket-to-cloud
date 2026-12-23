"""Boards client against a mocked HTTP session."""
from unittest.mock import MagicMock

from hsagent.boards import Boards
from hsagent.config import Config


def boards_with(response_json):
    config = Config(llm_base_url="", llm_api_key="", llm_model="", azdo_org_url="https://dev.azure.com/org",
                    azdo_project="proj", azdo_pat="x" * 52, pipeline_name="app", result_artifact="result",
                    fake_pipeline=False, poll_seconds=1, run_timeout_s=5, log_level="INFO")
    session = MagicMock()
    resp = MagicMock(status_code=200, content=b"{}")
    resp.json.return_value = response_json
    session.request.return_value = resp
    session.headers = {}
    return Boards(config, session), session


def test_set_tags_replaces_instead_of_merging():
    boards, session = boards_with({})
    boards.set_tags(7, ["test", "agent:deployed", "test"])
    ops = session.request.call_args.kwargs["json"]
    assert ops == [{"op": "replace", "path": "/fields/System.Tags", "value": "test; agent:deployed"}]


def test_find_tickets_skips_internal_and_incident():
    boards, session = boards_with({"workItems": [{"id": 3}, {"id": 5}]})
    assert boards.find_tickets() == [3, 5]
    query = session.request.call_args.kwargs["json"]["query"]
    assert "NOT CONTAINS 'internal'" in query and "NOT CONTAINS 'incident'" in query


def test_get_reads_bug_repro_steps_when_no_description():
    boards, _ = boards_with({"id": 9, "rev": 2, "fields": {"System.WorkItemType": "Bug", "System.State": "New",
                             "System.Title": "t", "Microsoft.VSTS.TCM.ReproSteps": "<p>Name: x</p>",
                             "System.Tags": "a; agent:queued"}})
    t = boards.get(9)
    assert t.description == "<p>Name: x</p>" and t.tag_value("agent:") == "queued"


def test_comments_keep_the_author_id():
    boards, _ = boards_with({"comments": [
        {"id": 2, "text": "b", "createdDate": "2026-12-20T01", "createdBy": {"id": "u-2", "displayName": "B"}},
        {"id": 1, "text": "a", "createdDate": "2026-12-20T00", "createdBy": {"id": "u-1", "displayName": "A"}},
        {"id": 3, "text": "gone", "isDeleted": True}]})
    assert [(c.id, c.author_id) for c in boards.comments(7)] == [(1, "u-1"), (2, "u-2")]


def test_whoami_is_the_token_owner_and_is_cached():
    boards, session = boards_with({"authenticatedUser": {"id": "owner-1"}})
    assert boards.whoami() == "owner-1" and boards.whoami() == "owner-1"
    assert session.request.call_count == 1
