"""支持 ``python -m tools.knowledge_curation ...`` 调用。"""

from tools.knowledge_curation.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
