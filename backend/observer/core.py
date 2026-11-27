"""
Observer Agent core service.
Executes turn-by-turn observation and comprehensive conversation scorecards.
"""
from __future__ import annotations

import logging
from typing import Optional, Literal, Any
from pydantic import BaseModel, Field

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableLambda

from ..core.llm import get_observer
from .constants import (
    DIMENSIONS,
    MAX_DELTA,
    SMOOTHING_ALPHA,
    OBSERVER_HISTORY_WINDOW,
    SUMMARY_REFRESH_INTERVAL,
    REALISM_METRIC_KEYS,
)
from .schemas import (
    TurnEvent,
    DyadState,
    TurningPoint,
    TurnObservation,
    ConversationScorecard,
)
from .math_utils import apply_dyad_deltas

logger = logging.getLogger(__name__)

class _ObserverTurnLLMOutput(BaseModel):
    sentiment: Literal["positive", "neutral", "negative"] = "neutral"
    sentiment_score: float = Field(default=0.0, ge=-1.0, le=1.0)
    emotion_labels: list[str] = Field(default_factory=list)
    dyad_deltas: dict[str, dict[str, float]] = Field(default_factory=dict)
    key_event: Optional[str] = None
    turning_point_reason: Optional[str] = None


class _ScorecardLLMOutput(BaseModel):
    persona_consistency: float = 7.0
    emotional_realism: float = 7.0
    conversational_coherence: float = 7.0
    goal_alignment: float = 7.0
    conflict_realism: float = 7.0
    social_plausibility: float = 7.0
    overall_realism: float = 7.0
    goal_success: dict[str, float] = Field(default_factory=dict)
    outcome_category: Literal["Best Case", "Most Likely", "Worst Case"] = "Most Likely"
    key_turning_points: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    summary: str = ""

# The parser instructions are part of the prompt, and the chain below owns the complete
# prompt -> model -> JSON -> Pydantic-validation path.
_turn_parser = JsonOutputParser(pydantic_object=_ObserverTurnLLMOutput)
_scorecard_parser = JsonOutputParser(pydantic_object=_ScorecardLLMOutput)

_turn_prompt = ChatPromptTemplate.from_messages([
    ("system", """You are an expert socio-emotional behavioral observer analyzing a real-time conversation.
Return only one valid JSON object. Do not use Markdown fences or commentary.

Participants: {participants}
Conversation summary: {rolling_summary}
Recent dialogue:
{recent_dialogue}

Latest turn:
Speaker: {speaker}
Listeners: {listeners}
Message: {message}

Current directed relationship states:
{current_dyads}

Rules:
- Classify sentiment as positive, neutral, or negative.
- sentiment_score must be between -1.0 and 1.0.
- Use 1 to 3 concise emotion labels.
- Include directed dyad deltas for the latest turn. Each dimension delta must be between -10.0 and 10.0.
- key_event and turning_point_reason should be null when there is no notable inflection point.

{format_instructions}"""),
]).partial(format_instructions=_turn_parser.get_format_instructions())

_scorecard_prompt = ChatPromptTemplate.from_messages([
    ("system", """You are an expert conversation evaluator performing post-simulation realism analysis.
Return only one valid JSON object. Do not use Markdown fences or commentary.

Scenario: {scenario_description}
Participants: {participants}
Dialogue:
{dialogue}

Score the conversation using the requested schema. Keep recommendations and turning points concise.
{format_instructions}"""),
]).partial(format_instructions=_scorecard_parser.get_format_instructions())


class SessionState:
    """In-memory state tracker for an ongoing observed session."""

    def __init__(self, session_id: str, scenario_description: str = "") -> None:
        self.session_id: str = session_id
        self.scenario_description: str = scenario_description
        self.participants: set[str] = set()
        self.dyads: dict[str, DyadState] = {}
        self.turns: list[TurnEvent] = []
        self.observations: list[TurnObservation] = []
        self.turning_points: list[TurningPoint] = []
        self.rolling_summary: str = ""


def _normalize_dyad_deltas(
    raw_deltas: dict[str, Any],
    session: SessionState,
    speaker: str,
    listeners: list[str],
) -> dict[str, dict[str, float]]:
    """
    Robustly maps raw LLM delta outputs onto the session's active dyad keys.
    Handles flat dimension maps, alternate casing/underscores, and single-party keys.
    """
    normalized: dict[str, dict[str, float]] = {}
    if not raw_deltas:
        return normalized

    effective_listeners = listeners or [p for p in session.participants if p != speaker]
    primary_listener = effective_listeners[0] if effective_listeners else ""
    primary_key = (
        f"{speaker}->{primary_listener}"
        if primary_listener
        else (list(session.dyads.keys())[0] if session.dyads else "")
    )

    # Check if raw_deltas is a flat dictionary of dimensions: e.g. {"tension": 1.0, "trust": -1.0}
    is_flat_dims = any(k in DIMENSIONS for k in raw_deltas.keys())
    if is_flat_dims:
        clean_deltas: dict[str, float] = {}
        for dim, val in raw_deltas.items():
            if dim in DIMENSIONS:
                if isinstance(val, (int, float)):
                    clean_deltas[dim] = float(val)
                elif isinstance(val, dict):
                    clean_deltas[dim] = float(val.get("delta", val.get("value", 0.0)))
        if clean_deltas and primary_key:
            normalized[primary_key] = clean_deltas
        return normalized

    # Otherwise, iterate through entries
    for raw_key, raw_val in raw_deltas.items():
        if not isinstance(raw_val, dict):
            continue
        clean_deltas = {}
        for dim, val in raw_val.items():
            if dim in DIMENSIONS:
                if isinstance(val, (int, float)):
                    clean_deltas[dim] = float(val)
                elif isinstance(val, dict):
                    clean_deltas[dim] = float(val.get("delta", val.get("value", 0.0)))

        if not clean_deltas:
            continue

        target_pair: Optional[str] = None
        if raw_key in session.dyads:
            target_pair = raw_key
        elif "->" in raw_key:
            parts = raw_key.split("->", 1)
            p1_norm = parts[0].replace("_", " ").strip().lower()
            p2_norm = parts[1].replace("_", " ").strip().lower()
            for existing_key in session.dyads:
                e_parts = existing_key.split("->", 1)
                if len(e_parts) == 2:
                    e1, e2 = e_parts[0].strip().lower(), e_parts[1].strip().lower()
                    if (p1_norm in e1 or e1 in p1_norm) and (p2_norm in e2 or e2 in p2_norm):
                        target_pair = existing_key
                        break
        else:
            p_norm = raw_key.replace("_", " ").strip().lower()
            for existing_key in session.dyads:
                e_parts = existing_key.split("->", 1)
                if len(e_parts) == 2:
                    e1 = e_parts[0].strip().lower()
                    if p_norm in e1 or e1 in p_norm:
                        target_pair = existing_key
                        break

        if not target_pair and primary_key:
            target_pair = primary_key

        if target_pair:
            if target_pair not in normalized:
                normalized[target_pair] = {}
            normalized[target_pair].update(clean_deltas)

    return normalized


class ObserverService:
    """
    Real-time socio-emotional dialogue observer.
    Analyzes turn events, computes relational dyad deltas, and derives trajectories.
    """

    def __init__(self, llm_client: Optional[Any] = None) -> None:
        # The Observer owns the observer model.  The optional argument remains
        # available for dependency injection in tests and custom deployments.
        self._llm = llm_client or get_observer()
        self._sessions: dict[str, SessionState] = {}

    def _invoke_structured_chain(
        self,
        prompt: ChatPromptTemplate,
        parser: JsonOutputParser,
        output_schema: type[BaseModel],
        values: dict[str, Any],
    ) -> BaseModel:
        """Invoke an LCEL prompt/model/parser chain.

        The production path is a native LangChain runnable returned by
        ``backend.core.llm.get_observer``. The compatibility branch keeps
        existing lightweight injected test doubles compatible with the service
        API without making the Observer depend on Knowledge Limiter code.
        """
        if not isinstance(self._llm, Runnable) and hasattr(self._llm, "complete_structured"):
            return self._llm.complete_structured(
                messages=[], output_schema=output_schema,
                temperature=0.0,
            )

        chain = (
            prompt
            | self._llm
            | RunnableLambda(
                lambda response: self._log_model_output(
                    response, output_schema.__name__
                )
            )
            | parser
            | RunnableLambda(output_schema.model_validate)
        )
        return chain.invoke(values)

    @staticmethod
    def _log_model_output(response: Any, output_name: str) -> Any:
        """Log the raw model response before JSON parsing, without mutating it."""
        content = getattr(response, "content", response)
        metadata = getattr(response, "response_metadata", {})
        logger.warning(
            "Observer raw %s model response: content=%r metadata=%r",
            output_name,
            content,
            metadata,
        )
        return response

    def get_or_create_session(
        self,
        session_id: str,
        participants: Optional[list[str]] = None,
        scenario_description: str = "",
    ) -> SessionState:
        if session_id not in self._sessions:
            session = SessionState(session_id=session_id, scenario_description=scenario_description)
            if participants:
                for p in participants:
                    session.participants.add(p)
                self._initialize_dyads(session)
            self._sessions[session_id] = session
        else:
            session = self._sessions[session_id]
            if scenario_description and not session.scenario_description:
                session.scenario_description = scenario_description
            if participants:
                for p in participants:
                    session.participants.add(p)
                self._initialize_dyads(session)
        return self._sessions[session_id]

    def _initialize_dyads(self, session: SessionState) -> None:
        plist = sorted(list(session.participants))
        for i, p1 in enumerate(plist):
            for j, p2 in enumerate(plist):
                if p1 != p2:
                    key = f"{p1}->{p2}"
                    if key not in session.dyads:
                        state = DyadState.initial(p1, p2)
                        session.dyads[key] = state

    def _ensure_dyads_for_parties(self, session: SessionState, speaker: str, listeners: list[str]) -> None:
        session.participants.add(speaker)
        for l in listeners:
            session.participants.add(l)

        effective_listeners = listeners
        if not effective_listeners:
            effective_listeners = [p for p in session.participants if p != speaker]

        for listener in effective_listeners:
            for p1, p2 in [(speaker, listener), (listener, speaker)]:
                key = f"{p1}->{p2}"
                if key not in session.dyads:
                    state = DyadState.initial(p1, p2)
                    session.dyads[key] = state

    def observe_turn(self, event: TurnEvent) -> TurnObservation:
        """
        Observes a single conversation turn and computes updated dyad states.
        Guaranteed to return a valid TurnObservation (applies degraded mode fallback on error).
        """
        session = self.get_or_create_session(event.session_id)
        session.turns.append(event)

        listeners = event.listeners or [p for p in session.participants if p != event.speaker]
        self._ensure_dyads_for_parties(session, event.speaker, listeners)

        # Build prompt context
        recent_turns = session.turns[-OBSERVER_HISTORY_WINDOW:]
        current_dyads = list(session.dyads.values())

        recent_dialogue = "\n".join(
            f"{turn.speaker}: {turn.message}" for turn in recent_turns
        ) or "(Beginning of conversation)"
        dyad_text = "\n".join(
            f"- {dyad.from_party} -> {dyad.to_party}: "
            f"Trust={dyad.trust}, Rapport={dyad.rapport}, Tension={dyad.tension}, "
            f"Respect={dyad.respect}, PowerBalance={dyad.power_balance}"
            for dyad in current_dyads
        ) or "(No relationship state established yet)"
        prompt_values = {
            "participants": ", ".join(sorted(session.participants)),
            "rolling_summary": session.rolling_summary or "(Beginning of conversation)",
            "recent_dialogue": recent_dialogue,
            "speaker": event.speaker,
            "listeners": ", ".join(event.listeners) if event.listeners else "All participants",
            "message": event.message,
            "current_dyads": dyad_text,
        }

        # LLM call with 1 retry, temperature 0.0
        parsed_llm: Optional[_ObserverTurnLLMOutput] = None
        for attempt in range(2):
            try:
                parsed_llm = self._invoke_structured_chain(
                    prompt=_turn_prompt,
                    parser=_turn_parser,
                    output_schema=_ObserverTurnLLMOutput,
                    values=prompt_values,
                )
                break
            except Exception as exc:
                logger.warning(
                    "Observer LLM call failed for session %s turn %s (attempt %d/2): %s",
                    event.session_id,
                    event.turn_index,
                    attempt + 1,
                    exc,
                )

        # Degraded fallback if LLM failed
        if parsed_llm is None:
            logger.error(
                "Observer degraded mode activated for session %s turn %s",
                event.session_id,
                event.turn_index,
            )
            observation = TurnObservation(
                session_id=event.session_id,
                turn_index=event.turn_index,
                speaker=event.speaker,
                sentiment="neutral",
                sentiment_score=0.0,
                emotion_labels=[],
                dyad_deltas={},
                dyad_states=list(session.dyads.values()),
                key_event="Observer evaluation degraded (fallback applied)",
                confidence=0.0,
                degraded=True,
            )
            session.observations.append(observation)
            return observation

        # Normalize and map deltas to active dyads
        normalized_deltas = _normalize_dyad_deltas(
            parsed_llm.dyad_deltas,
            session=session,
            speaker=event.speaker,
            listeners=listeners,
        )

        turn_turning_points: list[TurningPoint] = []
        reason = parsed_llm.turning_point_reason or parsed_llm.key_event or ""

        for pair_key, deltas in normalized_deltas.items():
            if pair_key not in session.dyads:
                parts = pair_key.split("->")
                if len(parts) == 2:
                    p1, p2 = parts[0].strip(), parts[1].strip()
                    session.dyads[pair_key] = DyadState.initial(p1, p2)

            if pair_key in session.dyads:
                current_state = session.dyads[pair_key]
                new_state, tps = apply_dyad_deltas(
                    current=current_state,
                    deltas=deltas,
                    clamp_limit=MAX_DELTA,
                    alpha=SMOOTHING_ALPHA,
                    reason=reason,
                    turn_index=event.turn_index,
                )
                session.dyads[pair_key] = new_state
                turn_turning_points.extend(tps)
                session.turning_points.extend(tps)

        # Build turn observation
        observation = TurnObservation(
            session_id=event.session_id,
            turn_index=event.turn_index,
            speaker=event.speaker,
            sentiment=parsed_llm.sentiment,
            sentiment_score=parsed_llm.sentiment_score,
            emotion_labels=parsed_llm.emotion_labels,
            dyad_deltas=normalized_deltas if normalized_deltas else parsed_llm.dyad_deltas,
            dyad_states=list(session.dyads.values()),
            key_event=parsed_llm.key_event,
            confidence=1.0,
            degraded=False,
        )
        session.observations.append(observation)

        # Refresh rolling summary periodically
        if len(session.turns) % SUMMARY_REFRESH_INTERVAL == 0:
            self._update_rolling_summary(session)

        return observation

    def _update_rolling_summary(self, session: SessionState) -> None:
        """Periodically synthesizes a concise 2-sentence summary of the dialogue."""
        try:
            recent_turns_text = "\n".join(
                f"{t.speaker}: {t.message}" for t in session.turns[-8:]
            )
            prompt = (
                f"Summarize the relationship dynamic and current topic of this ongoing conversation in 2 concise sentences:\n\n"
                f"{recent_turns_text}\n\nSummary:"
            )
            if not isinstance(self._llm, Runnable) and hasattr(self._llm, "complete"):
                summary = self._llm.complete(
                    [{"role": "user", "content": prompt}],
                    temperature=0.0,
                )
            else:
                response = self._llm.invoke([{"role": "user", "content": prompt}])
                summary = response.content
            session.rolling_summary = str(summary).strip()
        except Exception as exc:
            logger.warning("Rolling summary update failed for session %s: %s", session.session_id, exc)

    def finalize(self, session_id: str) -> ConversationScorecard:
        """
        Runs comprehensive post-conversation evaluation and generates scorecard.
        """
        session = self._sessions.get(session_id)
        if not session:
            return ConversationScorecard(
                session_id=session_id,
                summary="Session not found",
            )

        dialogue = "\n".join(
            f"Turn {turn.turn_index} — {turn.speaker}: {turn.message}"
            for turn in session.turns
        ) or "(No dialogue recorded)"
        prompt_values = {
            "scenario_description": session.scenario_description or "(Not provided)",
            "participants": ", ".join(sorted(session.participants)),
            "dialogue": dialogue,
        }

        # LLM completion with fallback
        parsed: Optional[_ScorecardLLMOutput] = None
        for attempt in range(2):
            try:
                parsed = self._invoke_structured_chain(
                    prompt=_scorecard_prompt,
                    parser=_scorecard_parser,
                    output_schema=_ScorecardLLMOutput,
                    values=prompt_values,
                )
                break
            except Exception as exc:
                logger.warning(
                    "Scorecard evaluation failed for session %s (attempt %d/2): %s",
                    session_id,
                    attempt + 1,
                    exc,
                )

        if parsed is None:
            # Fallback degraded scorecard
            return ConversationScorecard(
                session_id=session_id,
                persona_consistency=7.0,
                emotional_realism=7.0,
                conversational_coherence=7.0,
                goal_alignment=7.0,
                conflict_realism=7.0,
                social_plausibility=7.0,
                overall_realism=7.0,
                goal_success={p: 0.5 for p in session.participants},
                outcome_category="Most Likely",
                key_turning_points=[f"Turn {tp.turn_index}: {tp.dimension} ({tp.reason})" for tp in session.turning_points[:3]],
                recommendations=["Observer analysis completed with fallback scores due to LLM timeout."],
                summary="Simulation concluded. Degraded evaluation generated.",
            )

        return ConversationScorecard(
            session_id=session_id,
            persona_consistency=parsed.persona_consistency,
            emotional_realism=parsed.emotional_realism,
            conversational_coherence=parsed.conversational_coherence,
            goal_alignment=parsed.goal_alignment,
            conflict_realism=parsed.conflict_realism,
            social_plausibility=parsed.social_plausibility,
            overall_realism=parsed.overall_realism,
            goal_success=parsed.goal_success,
            outcome_category=parsed.outcome_category,
            key_turning_points=parsed.key_turning_points,
            recommendations=parsed.recommendations,
            summary=parsed.summary,
        )
