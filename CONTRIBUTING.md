# Contributing to OpenPOGS

Thank you for helping. OpenPOGS has been tested on one telescope setup so far, so reports from other hardware are as
valuable as code.

## Ways to help

- **Report a bug**: [open an issue](https://github.com/qrbit-labs/openpogs/issues/new/choose) with the steps to
  reproduce it and the logs.
- **Report your hardware**: tell us how OpenPOGS works with your mount or camera, even if it doesn't. The *hardware
  report* issue form asks for what we need.
- **Add a mount or camera**: see [Supported hardware](docs/hardware.rst) for what a mount driver needs, and
  *Writing a driver* in [ARCHITECTURE.md](ARCHITECTURE.md). Many mounts need a change in their INDI driver rather
  than in OpenPOGS.
- **Work on the [roadmap](https://github.com/qrbit-labs/openpogs/issues?q=is%3Aissue+label%3Aroadmap)**.
- **Improve the documentation.**

For a large change, open an issue first so we can agree on the approach before you write the code.

## Setting up

Follow the [installation guide](docs/installation.rst). *Trying INDI without hardware* there sets up INDI and the
SatTrack Mount Simulator, so you can test the INDI path without a telescope.

[ARCHITECTURE.md](ARCHITECTURE.md) is the developer guide: how the pieces fit, how to write a driver, the simulator,
INDI and the tests.

## Checks

CI runs these on every pull request; run them before you push. The linter isn't in `requirements.txt`, so install
the version CI uses first:

    pip install ruff==0.17.1
    python -m unittest discover -s tests -t .
    ruff check .

Tests that need INDI's simulators or the SatTrack Mount Simulator are skipped when those aren't installed, as they
are in CI.

The equivalence tests compare the code with the original pypogs code, which they read from the git history, so
they need a full clone (not `--depth 1`).

If you change tracking, alignment or a driver, also track a simulated pass end to end, from open loop to fine
tracking (about a minute):

    python tests/regression/closed_loop_sim.py

Try changes on the simulator before real hardware.

## Pull requests

- One topic per pull request, against `main`.
- Tests for new behaviour, and for bug fixes a test that fails without the fix.
- An entry in [CHANGELOG.md](CHANGELOG.md), under the next version at the top, with a link to the pull request.
- An update to ARCHITECTURE.md if you change the design, and to the documentation if you change what users see.
- No style-only changes to the code inherited from pypogs or to `tetra3/`. The linter checks for bugs only, so that
  this code keeps its history.

## License

OpenPOGS is released under the [Apache License 2.0](LICENSE). By contributing, you agree that your contributions are
released under the same license (section 5 of the license). Keep the copyright headers in files that come from
pypogs, and don't add copyright headers to new files.
