# Thin wrapper: every target runs the same command as `python tasks.py <target>`,
# so Windows users without make get identical behaviour.
PY ?= python

.PHONY: test sim compare lint

test sim compare lint:
	$(PY) tasks.py $@
