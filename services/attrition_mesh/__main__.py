"""Module entrypoint for `python -m services.attrition_mesh`."""

import sys

from services.attrition_mesh.mesh_node import main

if __name__ == "__main__":
    sys.exit(main())
