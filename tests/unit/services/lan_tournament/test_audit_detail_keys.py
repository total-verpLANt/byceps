"""
tests.unit.services.lan_tournament.test_audit_detail_keys
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every data key that the module writes into the audit log is labelled,
hidden, or shown elsewhere in the row.

The keys are read from the source, so a new one fails here until the
audit page knows it.
"""

import ast

import pytest

from byceps.services.lan_tournament import (
    audit_view_helpers,
    tournament_request_service,
)

from tests.unit.services.lan_tournament.test_audit_page_labels import (
    _call_name,
    _Collector,
    _module_sources,
    _SINK,
)


class _KeyCollector(_Collector):
    """Follow the `data` of `create_log_entry` to its literal keys."""

    def run(self):
        self.keys = set()
        self.nested = set()
        self._kwarg_helpers = set()
        done = set()
        progress = True
        while progress:
            progress = False
            for number, (module, function, call) in enumerate(self.calls):
                for param, position in self._data_params(module, call):
                    if (number, param) in done:
                        continue
                    done.add((number, param))
                    progress = True
                    argument = self._argument(call, param, position)
                    if argument is not None:
                        self.keys |= self._keys(
                            module, function, argument, set()
                        )
            for number, (module, function, call) in enumerate(self.calls):
                for helper, explicit in list(self._kwarg_helpers):
                    if _call_name(call) != helper or (number, helper) in done:
                        continue
                    done.add((number, helper))
                    progress = True
                    for keyword in call.keywords:
                        if keyword.arg is None:
                            self.keys |= self._keys(
                                module, function, keyword.value, set()
                            )
                        elif keyword.arg not in explicit:
                            self.keys.add(keyword.arg)
        return self

    def _data_params(self, module, call):
        if _call_name(call) == _SINK:
            return [('data', None)]
        return self._event_params(module, call)

    def _argument(self, call, param, position):
        for keyword in call.keywords:
            if keyword.arg == param:
                return keyword.value
        if position is not None and position < len(call.args):
            return call.args[position]
        return None

    def _keys(self, module, function, node, seen):
        def of(other, context=function):
            return self._keys(module, context, other, seen)

        if isinstance(node, ast.Constant) and node.value is None:
            return set()
        if isinstance(node, ast.Dict):
            keys = set()
            for key, value in zip(node.keys, node.values, strict=True):
                if key is None:
                    keys |= of(value)
                elif isinstance(key, ast.Constant):
                    keys.add(key.value)
                    self.nested |= self._inner(module, function, value, set())
                else:
                    self._fail(module, key)
            return keys
        if isinstance(node, ast.DictComp):
            return of(node.generators[0].iter.func.value)
        if isinstance(node, ast.IfExp):
            return of(node.body) | of(node.orelse)
        if isinstance(node, ast.BoolOp):
            return set().union(*(of(value) for value in node.values))
        if isinstance(node, ast.Name):
            return self._keys_of_name(module, function, node, seen)
        if isinstance(node, ast.Call):
            name = _call_name(node)
            local = self.functions.get((module, name))
            called = (
                [local]
                if local
                else [f for (_, n), f in self.functions.items() if n == name]
            )
            if len(called) == 1:
                keys = set()
                for statement in ast.walk(called[0]):
                    if isinstance(statement, ast.Return) and statement.value:
                        keys |= of(statement.value, called[0])
                return keys

        self._fail(module, node)
        return set()

    def _inner(self, module, function, node, seen):
        """Return the literal keys of mappings nested in a data value."""

        def of(other, context=function):
            return self._inner(module, context, other, seen)

        if isinstance(node, ast.Dict):
            literal = {
                k.value for k in node.keys if isinstance(k, ast.Constant)
            }
            return literal.union(*(of(value) for value in node.values))
        if isinstance(node, ast.DictComp):
            return of(node.value)
        if isinstance(node, ast.IfExp):
            return of(node.body) | of(node.orelse)
        if isinstance(node, ast.Name) and function is not None:
            key = (module, function.name, node.id)
            if key in seen:
                return set()
            seen.add(key)
            return set().union(
                *(
                    of(statement.value)
                    for statement in ast.walk(function)
                    if isinstance(statement, (ast.Assign, ast.AnnAssign))
                    and statement.value
                    and any(
                        isinstance(t, ast.Name) and t.id == node.id
                        for t in getattr(statement, 'targets', None)
                        or [statement.target]
                    )
                )
            )
        if isinstance(node, ast.Call):
            called = self.functions.get((module, _call_name(node)))
            if called is None or (module, called.name) in seen:
                return set()
            seen.add((module, called.name))
            return set().union(
                *(
                    of(statement.value, called)
                    for statement in ast.walk(called)
                    if isinstance(statement, ast.Return) and statement.value
                )
            )
        return set()

    @staticmethod
    def _updates(node, name):
        return (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'update'
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == name
        )

    def _keys_of_name(self, module, function, node, seen):
        if function is None or (module, function.name, node.id) in seen:
            return set()
        seen = seen | {(module, function.name, node.id)}
        keys, found = set(), False

        positional = [a.arg for a in function.args.args]
        keyword_only = [a.arg for a in function.args.kwonlyargs]
        if node.id in positional or node.id in keyword_only:
            position = (
                positional.index(node.id) if node.id in positional else None
            )
            self._helpers.setdefault((module, function.name), set()).add(
                (node.id, position)
            )
            found = True
        if function.args.kwarg and function.args.kwarg.arg == node.id:
            self._kwarg_helpers.add(
                (function.name, frozenset(positional + keyword_only))
            )
            found = True

        for statement in ast.walk(function):
            if self._updates(statement, node.id):
                for argument in statement.args:
                    keys |= self._keys(module, function, argument, seen)
                for keyword in statement.keywords:
                    if keyword.arg is None:
                        keys |= self._keys(
                            module, function, keyword.value, seen
                        )
                    else:
                        keys.add(keyword.arg)
                continue
            if isinstance(statement, ast.Assign):
                targets = statement.targets
            elif isinstance(statement, ast.AnnAssign) and statement.value:
                targets = [statement.target]
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id == node.id:
                    keys |= self._keys(module, function, statement.value, seen)
                    found = True
                elif (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == node.id
                ):
                    if isinstance(target.slice, ast.Constant):
                        keys.add(target.slice.value)
                    else:
                        self._fail(module, target)

        if not found:
            self._fail(module, node)
        return keys


@pytest.fixture(scope='module')
def written():
    return _KeyCollector(_module_sources()).run()


def _unknown(keys):
    return sorted(
        set(keys)
        - set(audit_view_helpers._DETAIL_LABELS)
        - audit_view_helpers._HIDDEN_KEYS
        - audit_view_helpers._ROW_KEYS
    )


def test_every_data_key_is_labelled_hidden_or_in_the_row(written):
    assert written.unresolved == []
    assert _unknown(written.keys) == []


def test_every_nested_key_is_labelled_or_hidden(written):
    known = (
        set(audit_view_helpers._NESTED_LABELS)
        | set(audit_view_helpers._DETAIL_LABELS)
        | audit_view_helpers._HIDDEN_KEYS
    )

    assert {'placement', 'points'} <= written.nested
    assert sorted(written.nested - known) == []


# One key for each way the source builds the data.
# fmt: off
@pytest.mark.parametrize('key', [
    'public_text',        # literal of a helper in the same module
    'decision_kind',      # spread of a returned dictionary   
    'pairing_id',         # returned by a function
    'ready_at',           # assigned to the returned dictionary
    'member_names',       # keyword collected by a helper
    'source',             # keyword collected by another helper
    'captain_user_id',    # mapping handed through to a restart
    'document_sha256',    # keyword of `create_tournament`
    'triggered_by',       # spread of a second dictionary
    'revoked_at',         # keyword of `dict.update`
])
# fmt: on
def test_collector_follows_dynamic_keys(written, key):
    assert key in written.keys


def test_collector_reports_a_new_key():
    source = (
        'def _stage_new_log(**details):\n'
        "    data = {'match_id': 1, **details}\n"
        "    data['added'] = 2\n"
        "    data.update({'merged': 3}, updated=4)\n"
        "    create_log_entry('x', None, None, data=data)\n"
        'def act():\n'
        '    _stage_new_log(brand_new=1)\n'
    )

    collector = _KeyCollector({'new_service.py': source}).run()

    assert _unknown(collector.keys) == [
        'added',
        'brand_new',
        'merged',
        'updated',
    ]


def test_every_editable_request_field_is_labelled():
    fields = tournament_request_service._EDITABLE_FIELDS

    assert [
        f for f in fields if f not in audit_view_helpers._FIELD_LABELS
    ] == []
