"""
tests.unit.services.lan_tournament.test_audit_page_labels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every audit event type that the module writes has a label and a group.

The event types are read from the source, so a new one fails here until
the audit page knows it.
"""

import ast
import pathlib

import pytest

from byceps.services.lan_tournament import audit_view_helpers


_MODULE = pathlib.Path('byceps/services/lan_tournament')
_LOG_SERVICE = 'tournament_log_service.py'
_SINK = 'create_log_entry'

_NEW_EVENT_TYPES = (
    'disqualification-lifted',
    'match-dispute-resolved',
    'match-dispute-sent',
    'match-dispute-withdrawn',
    'match-ruling-created',
    'missing-players-removed',
    'participant-disqualified',
)


class _Collector:
    """Follow the event type from `create_log_entry` to its literals.

    A function that hands a parameter on as event type is a helper; the
    calls of a helper are read in turn.
    """

    def __init__(self, sources):
        self.trees = {name: ast.parse(src) for name, src in sources.items()}
        self.functions = {}
        self.constants = {}
        self.calls = []
        for module, tree in self.trees.items():
            self._index(module, tree)

        self.event_types = set()
        self.unresolved = []
        self._helpers = {}

    def _index(self, module, tree):
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.constants.setdefault(target.id, set()).add(
                            node.value.value
                        )

        def visit(node, function):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions[(module, node.name)] = node
                function = node
            if isinstance(node, ast.Call):
                self.calls.append((module, function, node))
            for child in ast.iter_child_nodes(node):
                visit(child, function)

        visit(tree, None)

    def run(self):
        done = set()
        progress = True
        while progress:
            progress = False
            for number, (module, function, call) in enumerate(self.calls):
                for param, position in self._event_params(module, call):
                    if (number, param) in done:
                        continue
                    done.add((number, param))
                    progress = True
                    self._read_call(module, function, call, param, position)
        return self

    def _event_params(self, module, call):
        name = _call_name(call)
        if name == _SINK:
            return [('event_type', 0)]
        if (module, name) in self.functions:
            return list(self._helpers.get((module, name), ()))
        return [
            item
            for (_, helper), items in list(self._helpers.items())
            if helper == name
            for item in items
        ]

    def _read_call(self, module, function, call, param, position):
        argument = next(
            (k.value for k in call.keywords if k.arg == param), None
        )
        if argument is None and position is not None:
            if position < len(call.args):
                argument = call.args[position]
        if argument is None:
            if _call_name(call) == _SINK:
                self._fail(module, call)
            return

        for value in self._resolve(module, function, argument, set()):
            self.event_types.add(value)

    def _resolve(self, module, function, node, seen):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return {node.value}
            if node.value is None:
                return set()
        elif isinstance(node, ast.IfExp):
            return self._resolve(
                module, function, node.body, seen
            ) | self._resolve(module, function, node.orelse, seen)
        elif isinstance(node, ast.Name):
            return self._resolve_name(module, function, node, seen)
        elif isinstance(node, ast.Attribute) and node.attr in self.constants:
            return self.constants[node.attr]
        elif isinstance(node, ast.Call):
            called = self.functions.get((module, _call_name(node)))
            returns = [
                r.value
                for r in ast.walk(called or ast.Module(body=[]))
                if isinstance(r, ast.Return) and r.value is not None
            ]
            if returns:
                values = set()
                for value in returns:
                    values |= self._resolve(module, called, value, seen)
                return values

        self._fail(module, node)
        return set()

    def _resolve_name(self, module, function, node, seen):
        if function is not None:
            positional = [a.arg for a in function.args.args]
            keyword_only = [a.arg for a in function.args.kwonlyargs]
            if node.id in positional or node.id in keyword_only:
                position = (
                    positional.index(node.id) if node.id in positional else None
                )
                self._helpers.setdefault((module, function.name), set()).add(
                    (node.id, position)
                )
                return set()

            assigned = [
                statement.value
                for statement in ast.walk(function)
                if isinstance(statement, ast.Assign)
                and any(
                    isinstance(t, ast.Name) and t.id == node.id
                    for t in statement.targets
                )
            ]
            if assigned and node.id not in seen:
                values = set()
                for value in assigned:
                    values |= self._resolve(
                        module, function, value, seen | {node.id}
                    )
                return values

        if node.id in self.constants:
            return self.constants[node.id]

        self._fail(module, node)
        return set()

    def _fail(self, module, node):
        self.unresolved.append(f'{module}:{node.lineno} {ast.unparse(node)}')


def _call_name(call):
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return getattr(func, 'id', None)


def _module_sources():
    return {
        str(path.relative_to(_MODULE)): path.read_text()
        for path in sorted(_MODULE.rglob('*.py'))
    }


@pytest.fixture(scope='module')
def written():
    return _Collector(_module_sources()).run()


def _without_label_or_group(event_types):
    return {
        event_type: (
            event_type in audit_view_helpers.EVENT_LABELS,
            audit_view_helpers.group_of(event_type),
        )
        for event_type in sorted(event_types)
        if event_type not in audit_view_helpers.EVENT_LABELS
        or audit_view_helpers.group_of(event_type) is None
    }


def test_every_event_type_has_label_and_group(written):
    assert written.unresolved == []
    assert _without_label_or_group(written.event_types) == {}


# One type for each way the source builds it.
# fmt: off
@pytest.mark.parametrize('event_type', [
    'bracket-cleared',                  # literal
    'bracket-regenerated',              # conditional expression
    'match-pinned',                     # module constant, conditional
    'scheduled-action-run',             # module constant
    'participant-left',                 # helper in another module
    'participant-substitute-accepted',  # local variable, then helper
    'team-invitation-sent',             # two helpers in a row
    'match-readiness-reset',            # readiness `_audit`
    'seeding-swapped',                  # return values of a function
    'tournament-config-imported',       # keyword of `create_tournament`
])
# fmt: on
def test_collector_follows_dynamic_event_types(written, event_type):
    assert event_type in written.event_types


def test_collector_reads_the_whole_module(written):
    assert len(written.event_types) >= 75


def test_collector_reports_an_event_type_it_cannot_read():
    source = (
        'def act(data):\n'
        "    create_log_entry(data['kind'], None, None)\n"
        "    create_log_entry(f'x-{data}', None, None)\n"
    )

    collector = _Collector({'new_service.py': source}).run()

    assert len(collector.unresolved) == 2


def test_collector_follows_a_new_helper():
    source = (
        'def _stage_new_log(event_type):\n'
        '    create_log_entry(event_type, None, None)\n'
        'def act():\n'
        "    _stage_new_log('brand-new-event')\n"
    )

    collector = _Collector({'new_service.py': source}).run()

    assert collector.event_types == {'brand-new-event'}
    assert _without_label_or_group(collector.event_types) == {
        'brand-new-event': (False, None)
    }


@pytest.mark.parametrize('event_type', _NEW_EVENT_TYPES)
def test_new_event_types_have_label_and_group(event_type):
    assert _without_label_or_group({event_type}) == {}


def test_only_the_log_service_stores_entries():
    writers = {
        module
        for module, source in _module_sources().items()
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and _call_name(node) in ('persist_log_entry', 'DbTournamentLogEntry')
    }

    assert writers == {_LOG_SERVICE}


def test_each_type_belongs_to_one_group():
    members = [
        event_type
        for group in audit_view_helpers.EVENT_GROUPS.values()
        for event_type in group.event_types
    ]

    assert len(members) == len(set(members))


def test_no_group_prefix_reaches_into_another_group(written):
    every_type = written.event_types | set(audit_view_helpers.EVENT_LABELS)

    strays = [
        (prefix, event_type)
        for group in audit_view_helpers.EVENT_GROUPS.values()
        for prefix in group.event_types
        for event_type in every_type
        if event_type.startswith(prefix)
        and event_type not in group.event_types
    ]

    assert strays == []
