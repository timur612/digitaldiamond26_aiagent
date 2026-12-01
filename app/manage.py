from .agent.checkpoints import setup_checkpoints
from .backend import manage


def main():
    manage.main(setup_checkpoints=setup_checkpoints)


if __name__ == "__main__":
    main()
