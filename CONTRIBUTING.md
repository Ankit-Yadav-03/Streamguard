# Contributing

## Development setup

Use Python 3.11 or newer:

```powershell
python -m pip install -e ".[test,example]"
python -m pytest
```

## Tests

Run the suite and the coverage gate before submitting changes:

```powershell
python -m pytest --cov=stream_guard --cov=example --cov-report=term-missing --cov-fail-under=85
```

Do not weaken assertions or coverage requirements to obtain a passing result. If a test exposes a real defect, fix the defect or document the issue for maintainers.

## Change expectations

- Keep changes focused and document public behavior changes.
- Update API documentation for constructor or method changes.
- Update the changelog for user-visible changes.
- Run package build and metadata validation:

```powershell
python -m build
python -m twine check dist/*
```
