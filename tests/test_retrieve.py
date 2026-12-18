"""RAG for questions: every saved answer is searchable, and the answer model gets the closest passages."""

from jobagent.llm.embeddings import HashEmbedder
from jobagent.memory.repos import SqliteVectorStore
from jobagent.qa.memory import AnswersRepo
from jobagent.qa.retrieve import job_passages, profile_passages, relevant_context
from jobagent.qa.types import FormField

PROFILE = {
    "summary": ["Staff engineer building AI platforms."],
    "skills": ["Python", "AWS", "Kubernetes"],
    "experience": [
        {
            "company": "Acme",
            "title": "Staff Engineer",
            "start": "2019",
            "end": "",
            "bullets": ["Ran production workloads on AWS cloud platforms with Terraform", "Mentored 6 engineers"],
        }
    ],
    "education": [{"school": "Example University", "degree": "BSc Computer Science"}],
}


class CountingEmbedder(HashEmbedder):
    def __init__(self):
        super().__init__()
        self.texts = 0

    def embed(self, texts):
        self.texts += len(texts)
        return super().embed(texts)


def test_answers_saved_without_an_embedder_become_searchable(make_user):
    ctx, conn = make_user("alice")
    answers = AnswersRepo(ctx, conn)
    fld = FormField("Do you have experience with cloud platforms?", "text", (), True)
    a_id = answers.add(fld, None, "Yes, AWS for 6 years", "user", approved=True)  # like a web UI save
    emb = HashEmbedder()
    hits = answers.similar("experience with cloud platforms such as AWS", emb, 0.3, 5)
    assert [a.id for a, _ in hits] == [a_id]
    assert answers.index_missing(emb) == 0  # indexed once, not again


def test_profile_passages_carry_citable_paths():
    paths = dict(profile_passages(PROFILE))
    assert "experience[0].bullets[0]" in paths and "Staff Engineer at Acme" in paths["experience[0].bullets[0]"]
    assert "skills" in paths and "education[0]" in paths and "summary[0]" in paths


def test_job_descriptions_are_split_into_passages():
    jd = "About us" + chr(10) + "We build things." + chr(10) + "- 5+ years Python" + chr(10) + "- AWS or GCP"
    parts = job_passages(jd + chr(10) + "x " * 300)
    assert len(parts) >= 2 and all(len(p) <= 700 for p in parts)


def test_relevant_context_finds_the_closest_facts_and_caches_embeddings(make_user):
    ctx, conn = make_user("alice")
    store, emb = SqliteVectorStore(ctx, conn), CountingEmbedder()
    nl = chr(10)
    jd = nl.join(["We value mentoring.", "You will run services on AWS cloud platforms.", "Free lunch on Fridays."])
    q = "Proficiency with AWS cloud platforms"
    text = relevant_context(store, emb, q, PROFILE, jd)
    first_profile = next(ln for ln in text.splitlines() if ln.startswith("- profile:"))
    assert first_profile.startswith("- profile:experience[0].bullets[0]: ")
    assert "AWS cloud platforms" in text.split("Job description passages:")[1]
    used = emb.texts
    relevant_context(store, emb, q, PROFILE, jd)
    assert emb.texts - used == 1  # only the question is embedded again
    assert relevant_context(store, None, q, PROFILE, jd) == ""
