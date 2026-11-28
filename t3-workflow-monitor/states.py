"""Shared observed states and presentation for diagrams and agent execution."""

STATES = {
    'pending': {'label': 'Pending', 'symbol': '○', 'tone': 'neutral'},
    'queued': {'label': 'Queued', 'symbol': '◷', 'tone': 'blue'},
    'ongoing': {'label': 'Running', 'symbol': '▶', 'tone': 'yellow'},
    'waiting': {'label': 'Waiting', 'symbol': '◌', 'tone': 'grey'},
    'blocked': {'label': 'Blocked', 'symbol': '⊘', 'tone': 'red'},
    'finished': {'label': 'Completed', 'symbol': '✓', 'tone': 'green'},
    'failed': {'label': 'Failed', 'symbol': '×', 'tone': 'red'},
    'interrupted': {'label': 'Interrupted', 'symbol': '!', 'tone': 'orange'},
    'cancelled': {'label': 'Cancelled', 'symbol': '■', 'tone': 'neutral'},
    'skipped': {'label': 'Skipped', 'symbol': '↷', 'tone': 'neutral'},
    'unknown': {'label': 'Unknown', 'symbol': '?', 'tone': 'neutral'},
}

PLAN_STATUSES = {state: state for state in STATES} | {
    'completed': 'finished', 'running': 'ongoing', 'in_progress': 'ongoing',
    'inProgress': 'ongoing', 'active': 'ongoing', 'canceled': 'cancelled',
}
RUNTIME_STATUSES = PLAN_STATUSES | {'preparing': 'ongoing', 'starting': 'ongoing'}
RUN_IMPACTS = frozenset({'waiting', 'blocked', 'failed', 'interrupted', 'cancelled'})

# Each tuple is (dark border/text, dark fill, light border/text, light fill).
PALETTE = {
    'neutral': ('#b7adc5', '#383142', '#655b73', '#eeeaf3'),
    'grey': ('#9a9ca9', '#30313a', '#626571', '#ededf0'),
    'blue': ('#91b9f4', '#283e5c', '#245a9b', '#e4efff'),
    'yellow': ('#d5ad66', '#57462c', '#8f5f00', '#fff0cc'),
    'red': ('#ed818b', '#592e3c', '#c42f2f', '#fce0e4'),
    'green': ('#6db991', '#254b3d', '#16794a', '#e0f2e8'),
    'orange': ('#efad75', '#563b2a', '#9b4e0e', '#fff0e2'),
}


def execution_state(raw_status, *, waiting=False):
    return 'waiting' if waiting else RUNTIME_STATUSES.get(raw_status, 'unknown')


def state_css():
    """Emit only fixed definitions; no pack or runtime text enters CSS."""
    rules = []
    for appearance, offset in [('dark', 0), ('light', 2)]:
        scope = ':root' if appearance == 'dark' else ':root[data-appearance="light"]'
        variables = ''.join(f'--state-{tone}-color:{values[offset]};--state-{tone}-fill:{values[offset + 1]};'
                            for tone, values in PALETTE.items())
        rules.append(f'{scope}{{{variables}}}')
    for state, definition in STATES.items():
        tone = definition['tone']
        selectors = f'.state-tone[data-state="{state}"],#agent-workflow .node-shape[data-progress="{state}"]'
        rules.append(selectors + f'{{--state-color:var(--state-{tone}-color);--state-fill:var(--state-{tone}-fill);}}')
    for state in sorted(RUN_IMPACTS):
        tone = STATES[state]['tone']
        rules.append(f'#agent-workflow .node-shape[data-impact="{state}"]{{--state-color:var(--state-{tone}-color);--state-fill:var(--state-{tone}-fill);}}')
    return '\n'.join(rules)
