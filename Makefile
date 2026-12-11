PYTHON ?= python3
PYTHONPATH := src

.PHONY: test lint dry-run sync auth doctor calendars status init-config install-launchd

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -p "test_*.py" -v

dry-run:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m health_cal_sync sync --dry-run

sync:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m health_cal_sync sync

auth:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m health_cal_sync auth login

doctor:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m health_cal_sync doctor

calendars:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m health_cal_sync calendars

status:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m health_cal_sync status

init-config:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m health_cal_sync init-config

install-launchd:
	bash scripts/install_launchd.sh
