from typing import Literal, get_args, get_origin, get_type_hints

from ws_chat_contract import SERVER_EVENTS


_EVENTS = {get_args(get_type_hints(model)['type'])[0]: model for model in SERVER_EVENTS}


def assert_chat_events(events):
    """Check the actual producer payloads, excluding unrelated WS protocols."""
    checked = set()
    for event in events:
        kind = event.get('type')
        if kind == 'activity.update' and event.get('activity_source') != 'project_workers':
            continue
        model = _EVENTS.get(kind)
        if model is None:
            continue
        hints = get_type_hints(model)
        assert model.__required_keys__ <= event.keys() <= hints.keys(), (kind, event.keys())
        for key, value in event.items():
            hint = hints[key]
            if get_origin(hint) is Literal:
                assert value in get_args(hint), (kind, key)
            else:
                assert type(value) in (get_args(hint) or (hint,)), (kind, key, type(value))
        checked.add(kind)
    return checked
