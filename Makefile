.PHONY: test

test:
	PYTHONPATH=brain python3 -m unittest discover -s tests -t . -v
	node --test web/tests/*.test.mjs
