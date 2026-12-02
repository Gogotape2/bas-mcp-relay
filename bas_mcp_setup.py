"""Local BAS MCP setup/control entry point."""
from bas_control import main, detect, install_deps
from bas_clients import apply_codex

if __name__ == '__main__':
    main()
