#!/usr/bin/env python3
"""Test double for the tool-registry timeout test: sleeps far beyond any
reasonable timeout so the process-group kill path is exercised."""

import sys
import time

sys.stdin.read()
time.sleep(60)
