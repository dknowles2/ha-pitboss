# Contribution guidelines

We want it to be easy to contribute to this project. You can:

- Report a bug
- Discuss the code
- Submit a fix
- Propose a new feature

## We use GitHub for everything

We use GitHub for the code, issues, feature requests, and pull requests.

To propose a change to the code, open a pull request:

1. Fork the repo and create your branch from `main`.
2. If your change affects the documentation, update it.
3. Format and check your code with Ruff.
4. Test your change.
5. Open the pull request.

## Any contributions you make will be under the MIT Software License

When you submit code, you agree to release it under the [MIT License](http://choosealicense.com/licenses/mit/) that covers this project. If this is a problem for you, contact the maintainers.

## Report bugs in GitHub [issues](../../issues)

To report a bug, [open a new issue](../../issues/new/choose).

## Write a detailed bug report

A good bug report has:

- A short summary, with background if necessary
- Steps to reproduce
  - Be specific.
  - Include sample code if you can.
- What you expected to happen
- What actually happened
- Notes, such as a possible cause, or solutions that you tried and that did not work

## Use the same coding style

Use [Ruff](https://docs.astral.sh/ruff/) to format and check the code. CI runs the
same checks:

```sh
uv run ruff format .
uv run ruff check .
```

## Test your change

This custom component is based on the [integration_blueprint template](https://github.com/ludeeus/integration_blueprint).

It includes a development container that you can start from Visual Studio Code.
The container runs its own copy of Home Assistant, which uses the
[`configuration.yaml`](./configuration.yaml) file in this repo.

## License

When you contribute, you agree that your contributions are licensed under the MIT License.
