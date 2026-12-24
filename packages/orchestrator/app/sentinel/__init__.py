"""
Pulse Guard — watches a live app and reports what goes wrong.

It uses fixed rules only: no AI and no AI key. By default it watches and says
what it would do. With --act it may also restart an app or roll it back; the
code for that (docker_actions) is not loaded otherwise.
"""
