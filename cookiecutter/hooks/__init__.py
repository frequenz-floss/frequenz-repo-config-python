# License: MIT
# Copyright © 2026 Frequenz Energy-as-a-Service GmbH

"""Cookiecutter hooks.

Cookiecutter runs each hook as a standalone script and ignores this file. It is
here only so linters treat this directory as a regular package.

Without it, pylint 4.1.4 and later, or astroid 4.4.0 and later, fail with
`F0010` when linting this directory, because the installed `cookiecutter` package
has a `cookiecutter.hooks` module. See
https://github.com/pylint-dev/pylint/issues/11902.
"""
