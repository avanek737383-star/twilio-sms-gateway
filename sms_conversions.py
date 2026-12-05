"""Small, deterministic length/mass conversions; never execute model-generated code."""
import re
from decimal import Decimal


UNITS = {}
for name, dimension, factor, aliases in [
    ('km', 'length', '1000', 'km kilometer kilometers kilometre kilometres'),
    ('miles', 'length', '1609.344', 'mi mile miles'),
    ('m', 'length', '1', 'm meter meters metre metres'),
    ('cm', 'length', '0.01', 'cm centimeter centimeters centimetre centimetres'),
    ('mm', 'length', '0.001', 'mm millimeter millimeters millimetre millimetres'),
    ('feet', 'length', '0.3048', 'ft foot feet'),
    ('inches', 'length', '0.0254', 'in inch inches'),
    ('yards', 'length', '0.9144', 'yd yard yards'),
    ('kg', 'mass', '1', 'kg kilogram kilograms'),
    ('g', 'mass', '0.001', 'g gram grams'),
    ('lb', 'mass', '0.45359237', 'lb lbs pound pounds'),
    ('oz', 'mass', '0.028349523125', 'oz ounce ounces'),
]:
    for alias in aliases.split():
        UNITS[alias] = (name, dimension, Decimal(factor))

UNIT = '(?:' + '|'.join(sorted(UNITS, key=len, reverse=True)) + ')'
QUANTITY = re.compile(r'(?<![\w.,])([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(' + UNIT + r')\b', re.I)
TARGET = re.compile(r'\b(?:in|to|into|how many|how much)\s+(' + UNIT + r')\b', re.I)
CHALLENGE = re.compile(r'\b(?:are you sure|double.check|check (?:that|your|the)|is that (?:right|correct))\b', re.I)


def number(value):
    if value and abs(value) < Decimal('0.000001'):
        return format(value, '.6g')
    places = 6 if abs(value) < 10 else 3
    return format(value, f',.{places}f').rstrip('0').rstrip('.')


def checked_conversion(body, history):
    """Return a calculated answer for supported, unambiguous conversion requests."""
    target = TARGET.search(body)
    source_history = history
    if target is None and CHALLENGE.search(body):
        for index in range(len(history) - 1, -1, -1):
            if history[index]['role'] == 'user':
                target = TARGET.search(history[index]['content'])
                if target:
                    body = history[index]['content']
                    source_history = history[:index]
                break
    if target is None:
        return None
    dest = UNITS[target[1].lower()]
    quantities = QUANTITY.findall(body)
    if not quantities:
        # Follow-ups such as "how many miles is that?" use the preceding answer.
        for message in reversed(source_history):
            if message['role'] == 'assistant':
                quantities = QUANTITY.findall(message['content'])
                if quantities:
                    break
    unique = {(Decimal(value.replace(',', '')), UNITS[unit.lower()]) for value, unit in quantities}
    if not unique:
        return None
    if len(unique) != 1:
        return 'Which value and source unit should I convert? Please send one amount, for example: convert 384400 km to miles.'
    value, source = unique.pop()
    if source[1] != dest[1]:
        return 'Those units measure different things. Please give a source and target unit for the same kind of quantity.'
    if source[0] == dest[0]:
        return f'{number(value)} {source[0]} is already in {dest[0]}. Please specify a different target unit if needed.'
    result = value * source[2] / dest[2]
    if source[2] < dest[2]:
        divisor = dest[2] / source[2]
        formula = f'{number(value)} {source[0]} / {format(divisor, "f")} = {number(result)} {dest[0]}.'
    else:
        multiplier = source[2] / dest[2]
        formula = f'{number(value)} {source[0]} * {format(multiplier, ".10g")} = {number(result)} {dest[0]}.'
    return formula + ' Calculated from fixed unit factors; the original value may be approximate.'
