#!/usr/bin/env python3
"""
Check that the reviewed copy of a script is the SAME CODE as the version that took the data, so that
replacing comments and docstrings cannot have changed anything that runs.

    py -3 check_only_comments_changed.py as_run/rin_measurement review_rin_measurement

For every .py file in the first folder it parses both copies into Python's syntax tree (ast), removes the
docstrings, and compares the trees. Comments (# ...) never reach the tree, so they are ignored automatically.
Same tree = same program. A difference is reported per function / class, so you can see where it is.
"""

import ast
import os
import sys


def strip_docstrings(tree):
    """Remove the docstring (first statement that is a plain string) of the module, every class and every function."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                node.body = body[1:] or [ast.Pass()]
    return tree


def units(path):
    """File -> {name of each top-level function / class (and 'module level'): its tree as text}."""
    with open(path, encoding='utf-8') as fh:
        tree = strip_docstrings(ast.parse(fh.read(), filename=path))
    out, rest = {}, []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[node.name] = ast.dump(node, include_attributes=False)
        else:
            rest.append(ast.dump(node, include_attributes=False))
    out['(module level)'] = '\n'.join(rest)
    return out


def main(as_run, reviewed):
    ok = True
    for name in sorted(f for f in os.listdir(as_run) if f.endswith('.py')):
        b = os.path.join(reviewed, name)
        if not os.path.isfile(b):
            print('%-32s MISSING in %s' % (name, reviewed))
            ok = False
            continue
        ua, ub = units(os.path.join(as_run, name)), units(b)
        diff = sorted(k for k in set(ua) | set(ub) if ua.get(k) != ub.get(k))
        print('%-32s %s' % (name, 'same code' if not diff else 'CODE DIFFERS in: ' + ', '.join(diff)))
        ok = ok and not diff
    print('\nRESULT: %s' % ('only comments / docstrings differ' if ok else 'the code itself differs - see above'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1], sys.argv[2]))
