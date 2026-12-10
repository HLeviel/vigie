"""Rapport console du scoring (compteurs seulement), commun à ``radar run`` et ``match score``."""

from vigie.errors import failure_reason
from vigie.match.runner import MATCH_SOURCE, MatchReport


def describe_match(report: MatchReport) -> str:
    if report.failed:
        return "match : ÉCHEC" + failure_reason(report.error_message) + ", digest trié par date"
    line = (
        f"{MATCH_SOURCE} : à scorer={report.pending} scorées={report.scored} "
        f"exclues={report.excluded} appels LLM={report.llm_calls}"
    )
    if report.embedding_calls:
        line += (
            f"\nembeddings facturés : appels={report.embedding_calls} "
            f"textes={report.embedding_texts} jetons={report.embedding_tokens}"
        )
    llm = report.llm
    if llm is None:
        return line
    line += (
        f"\nétage LLM : candidates={llm.candidates} en cache={llm.cached} évaluées={llm.assessed} "
        f"invalides={llm.invalid} jetons={llm.prompt_tokens}/{llm.completion_tokens}"
    )
    if llm.truncated:
        line += f" (dont {llm.truncated} réponse(s) tronquée(s) : augmenter match.llm.max_tokens)"
    if llm.budget_reached:
        line += " (budget atteint : les offres restantes gardent leur score hybride)"
    if llm.failed:
        line += " ÉCHEC" + failure_reason(llm.error_message) + ", score hybride conservé"
    return line
