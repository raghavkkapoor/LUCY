"""Where Lucy finds her packages, and what runs the code she writes: engine.py --python-worker."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# Packages this Mac has for the same Python can be used too, after the ones that come with the app.
MORE_PACKAGES = "/Library/Frameworks/Python.framework/Versions/3.11/lib/python3.11/site-packages"
if os.path.isdir(MORE_PACKAGES) and MORE_PACKAGES not in sys.path:
    sys.path.append(MORE_PACKAGES)

# The code Lucy writes runs in this same file. This comes first, so those processes start quickly.
if __name__ == "__main__" and "--python-worker" in sys.argv:
    from helpers.lucy_tab import run_worker
    sys.exit(run_worker())
