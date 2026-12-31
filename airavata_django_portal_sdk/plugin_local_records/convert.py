"""Airavata's Thrift objects to and from JSON."""
from thrift.Thrift import TType


def _load(ttype, args, value):
    if ttype == TType.STRUCT:
        return from_json(args[0], value)
    if ttype in (TType.LIST, TType.SET):
        return [_load(args[0], args[1], item) for item in value]
    if ttype == TType.MAP:
        return {_load(args[0], args[1], k): _load(args[2], args[3], v) for k, v in value.items()}
    return int(value) if ttype in (TType.I32, TType.I64) else value  # keys of a JSON object are text


def from_json(cls, data):
    fields = {}
    for spec in filter(None, cls.thrift_spec):
        _, ttype, name, args, default = spec
        if data.get(name) is not None:
            fields[name] = _load(ttype, args, data[name])
        elif default is None and ttype in (TType.BOOL, TType.LIST):  # the portal insists on these
            fields[name] = False if ttype == TType.BOOL else []
    return cls(**fields)


def to_json(value):
    if hasattr(value, 'thrift_spec'):
        return {spec[2]: to_json(getattr(value, spec[2])) for spec in value.thrift_spec
                if spec and getattr(value, spec[2]) is not None}
    if isinstance(value, (list, set, tuple)):
        return [to_json(item) for item in value]
    if isinstance(value, dict):
        return {k: to_json(v) for k, v in value.items()}
    return value
