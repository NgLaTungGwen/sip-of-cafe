"""Cuts the test process off from the developer's repository and settings.

Every test module calls apply() before anything else. Tests run inside
`git rebase --exec` once wrote fixture config into the developer's repo
through an inherited GIT_DIR. The same kind of leak is open through HOME
(~/.gitconfig, ~/.claude, the runs store) and the global and system git
config (hooks, includes, aliases), so all of those point somewhere empty.
"""
import atexit
import os
import shutil
import tempfile

GIT_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")
# Set explicitly, these keep tools on the real home's config, data and caches.
XDG_VARS = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")


def apply():
    for var in GIT_VARS + XDG_VARS:
        os.environ.pop(var, None)
    home = tempfile.mkdtemp(prefix="bmad-test-home-")
    atexit.register(shutil.rmtree, home, True)
    gitconfig = os.path.join(home, ".gitconfig")
    open(gitconfig, "w").close()
    os.environ.update(HOME=home, USERPROFILE=home, GIT_CONFIG_GLOBAL=gitconfig, GIT_CONFIG_NOSYSTEM="1",
                      # No config gives an identity any more, and fixture
                      # commits (some made by the scripts under test) need one.
                      GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                      GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
