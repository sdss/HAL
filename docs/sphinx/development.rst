Development
===========

``HAL`` uses `uv <https://docs.astral.sh/uv/>`__ for dependency management and packaging. To create a virtual environment with an editable install of ``HAL`` and the development dependencies, clone the repository and run ::

    uv sync

Testing
-------

The tests need the `actorkeys <https://github.com/sdss/actorkeys>`__ product (``sdss5`` branch) in the Python path ::

    git clone -b sdss5 https://github.com/sdss/actorkeys ../actorkeys
    PYTHONPATH=../actorkeys/python uv run pytest tests/ -n 4

They do not require a connection to Tron or to the database.

Style and type checking
-----------------------

This project uses `ruff <https://docs.astral.sh/ruff/>`__ to lint and format the code and to sort the imports, with 88-character lines, and `ty <https://docs.astral.sh/ty/>`__ to check the `type hints <https://docs.python.org/3/library/typing.html>`__. Both are configured in ``pyproject.toml`` and enforced by the lint workflow. To run the same checks locally ::

    uv run ruff check src/ tests/
    uv run ruff format --check src/ tests/
    uv run ty check
