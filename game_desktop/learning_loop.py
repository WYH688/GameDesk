"""Bind evidence and feedback to one accepted, uninterrupted action batch."""
import base64


def context(store, entry, observation):
    data = entry.data
    experiences = store.recall(
        data['id'], data['game_id'], data.get('learning_scope', ''),
        query=data['goal'] + ' ' + str(observation.get('text', ''))[:2000], limit=8,
    )
    previous = None
    if entry.pending_learning_transition is not None:
        previous = store.get_transition(data['id'], entry.pending_learning_transition)
        if previous and previous.get('reviewable') and previous.get('review') is None:
            previous = dict(previous)
            previous['applied_experiences'] = store.get_applied_experiences(data['id'], previous['id'])
            previous['used_experience_ids'] = [item['id'] for item in previous['applied_experiences']]
            for side in ('before', 'after'):
                png = previous.pop(side + '_png', b'')
                previous[side + '_png_base64'] = base64.b64encode(png).decode('ascii') if png else ''
        else:
            previous = None
    return {'previous_transition': previous, 'experiences': experiences}


def accept_review(store, entry, decision, supplied):
    review = decision.review
    previous = supplied.get('previous_transition')
    if review is None or previous is None:
        return None
    if review.transition_id != previous['id'] or review.transition_id != entry.pending_learning_transition:
        return None
    result = store.review_transition(entry.data['id'], review.transition_id, review.model_dump())
    if result is not None:
        entry.pending_learning_transition = None
    return result


def record(store, entry, decision, before, after, supplied, execution_status, *, generation):
    allowed = {item['id'] for item in supplied.get('experiences', [])}
    applied = [value for value in decision.used_experience_ids if value in allowed]
    store.close_pending(entry.data['id'], 'The model did not review this transition before a newer action batch')
    transition_id = store.record_transition(
        entry.data['id'], entry.data['game_id'], entry.data.get('learning_scope', ''),
        before=before, after=after, actions=[action.model_dump(exclude_none=True) for action in decision.actions],
        expected_result=decision.expected_result, used_experience_ids=applied,
        execution_status=execution_status, generation=generation,
        proposed_lesson=decision.memory if execution_status == 'executed' else '',
        applicable_when=decision.applicable_when or str(before.get('text', ''))[:1000],
    )
    entry.pending_learning_transition = transition_id if execution_status == 'executed' else None
    return transition_id
