# Contributing to CodeGraphContext

We welcome contributions! Please follow these steps:

Join the [community Discord](https://discord.gg/dR4QY32uYQ) for questions and collaboration.
Read the [CI guide](CI.md) for local checks and how to request a PR graph.

## General Guidelines

*   Ensure your code adheres to the existing style and conventions of the project.
*   Write clear, concise, and well-documented code.
*   All new features or bug fixes should be accompanied by appropriate tests.
*   Keep your pull requests focused on a single feature or bug fix.

## Setting up Your Development Environment

1.  Fork the repository.
2.  Set up your development environment: `pip install -e ".[dev]"`
3.  Create a new branch for your feature or bugfix (e.g., `git checkout -b feature/my-new-feature`).

## Debugging

To enable detailed logging for debugging, use the CLI config command:

```bash
# Enable general application logs
cgc config set ENABLE_APP_LOGS DEBUG

# Enable low-level debug logs to a file (~/mcp_debug.log by default)
cgc config set DEBUG_LOGS true
```

You can also set these via environment variables: `ENABLE_APP_LOGS=DEBUG` or `DEBUG_LOGS=true`.

## Running Tests

Please refer to [TESTING.md](../docs/TESTING.md) for detailed instructions on running the test suite, adding new tests, and understanding the test architecture.

Quick summary:
```bash
./tests/run_tests.sh fast   # Run unit + integration tests
```

## Submitting Changes

1.  Write your code and add corresponding tests in the `tests/` directory.
2.  Ensure `fast` tests pass locally (`./tests/run_tests.sh fast`).
3.  Commit your changes with a descriptive commit message.
4.  Submit a pull request to the `main` branch.
