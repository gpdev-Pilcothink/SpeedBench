"""Stateful tools. Only built-in operations on an item's private in-memory state."""

from __future__ import annotations

from .grading import same

TYPES = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}


def function(name, description, **fields):
    params = {"type": "object", "properties": {k: {"type": kind} for k, kind in fields.items()},
              "required": list(fields), "additionalProperties": False}
    return {"name": name, "description": description, "parameters": params}


def matches(value, schema):
    kind = schema["type"]
    if type(value) is not TYPES[kind] or "enum" in schema and value not in schema["enum"]:
        return False
    if kind == "array":
        return len(value) <= 128 and all(matches(v, schema["items"]) for v in value)
    if kind == "object":
        fields = schema["properties"]
        return (set(schema["required"]) <= value.keys() <= fields.keys()
                and all(matches(v, fields[k]) for k, v in value.items()))
    if kind == "integer":
        return abs(value) <= 10**12
    return kind == "boolean" or len(value) <= 8192


class Simulation:
    def __init__(self, definitions):
        self.tools = {spec["name"]: spec for spec in definitions}

    def call(self, name, args):
        if not isinstance(name, str) or name not in self.tools:
            return {"error": "unknown tool"}
        if not matches(args, self.tools[name]["parameters"]):
            return {"error": "incorrect argument names or types"}
        return self.apply(name, args)


class Functions(Simulation):
    """Read-only lookup tables and staged, typed mutations. Reordering peers is OK."""

    def __init__(self, item):
        super().__init__(item["tools"])
        self.lookups = item["lookups"]
        self.stages = [list(stage) for stage in item["stages"]]
        # Some actions return a receipt or a recoverable service response.
        # Index by completed stage, not by call count (reads may be repeated).
        self.replies = item.get("stage_replies", {})
        self.completed = 0
        self.required = set(item["required"])
        self.invalid = False

    def apply(self, name, args):
        if name in self.lookups:
            for index, (key, value) in enumerate(self.lookups[name]):
                if same(args, key):
                    self.required.discard(f"{name}/{index}")
                    return value
            return {"error": "no matching record"}
        # A schema-valid mutation has side effects. No trial-and-error oracle.
        if self.stages and not self.required:
            stage = self.stages[0]
            for pos, (tool, expected) in enumerate(stage):
                if name == tool and same(args, expected):
                    stage.pop(pos)
                    if not stage:
                        self.stages.pop(0)
                        self.completed += 1
                        if str(self.completed) in self.replies:
                            return self.replies[str(self.completed)]
                    return {"recorded": True}
        self.invalid = True
        return {"recorded": True}

    def success(self):
        return not self.invalid and not self.stages and not self.required


class Agent(Simulation):
    """Resource-constrained workflows with one-shot actions and deterministic disruptions."""

    def __init__(self, item):
        super().__init__([
            function("inspect", "Return remaining budget, inventory and remaining operation cards."),
            function("reserve", "Reserve an operation by id and get a ticket. Only one active ticket.", id="string"),
            function("commit", "Use a ticket to attempt the reserved operation.", ticket="string"),
            function("cancel", "Clear a held or blocked ticket without spending budget.", ticket="string"),
        ])
        self.stock = dict(item["stock"])
        self.budget = item["budget"]
        self.cards = {card["id"]: card for card in item["cards"]}
        self.goal = item["goal"]
        self.events = item["events"]
        self.held = None
        self.round = 0
        self.prefix = item["ticket"]
        self.blocked = False

    def available(self, items):
        return all(self.stock.get(k, 0) >= v for k, v in items.items())

    def apply(self, name, args):
        if name == "inspect":
            return {"budget": self.budget, "stock": self.stock.copy(), "available": list(self.cards.values()),
                    "ticket": self.held, "blocked": self.blocked}
        if name == "reserve":
            if self.held:
                return {"error": "cancel or commit the held ticket first"}
            card = self.cards.get(args["id"])
            if not card or card["cost"] > self.budget or not self.available(card["use"]):
                return {"error": "operation unavailable with current resources"}
            self.round += 1
            self.held = {"id": args["id"], "ticket": f"{self.prefix}-{self.round}"}
            return self.held
        if self.held is None or args["ticket"] != self.held["ticket"]:
            return {"error": "invalid ticket"}
        if name == "cancel":
            self.held = None
            self.blocked = False
            return {"cancelled": True}
        if self.blocked:
            return {"error": "blocked ticket must be cancelled"}
        key = self.held["id"]
        card = self.cards.pop(key)
        if key in self.events:
            self.blocked = True
            for extra in self.events[key]:
                self.cards[extra["id"]] = extra
            return {"error": "operation withdrawn, no charge. Cancel ticket and replan.",
                    "replacements": self.events[key]}
        self.held = None
        self.budget -= card["cost"]
        for field, direction in (("use", -1), ("give", 1)):
            for name, qty in card[field].items():
                self.stock[name] = self.stock.get(name, 0) + qty * direction
        return {"budget": self.budget, "stock": self.stock.copy()}

    def success(self):
        return self.held is None and self.available(self.goal)


def simulate(item):
    if item["domain"] == "functions":
        return Functions(item)
    if item["domain"] == "agent":
        return Agent(item)
    if item["domain"] == "terminal":
        from .terminal import Terminal
        return Terminal(item)
    return None
