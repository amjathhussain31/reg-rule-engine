from services.agents.critic import Critic
from tests.agents_helpers import ScriptedClient


def test_critic_excludes_the_author_family_and_parses_findings():
    c = ScriptedClient({"findings": [{"severity": "high", "target": "OBL-1", "message": "wrong threshold"},
                                     {"severity": "bogus", "target": "x", "message": "dropped"}]}, model="cloud-fast")
    r = Critic(c).review("extraction_critic", ["circular:C"], "obligations of C", [{"id": "OBL-1"}], "text",
                         author_model="cloud-strong")
    assert c.calls[0]["exclude"] == ["openai-gpt-oss"] and c.calls[0]["task"] == "extraction_critic"
    assert [f.severity for f in r.findings] == ["high"] and r.blocking and r.model_used == "cloud-fast"


def test_unusable_critic_output_is_a_blocking_finding_not_a_pass():
    r = Critic(ScriptedClient("I think it is fine")).review("rule_critic", ["obligation:OBL-1"], "rule R",
                                                            {}, "t", author_model="cloud-strong")
    assert r.blocking and "human" in r.findings[0].message
