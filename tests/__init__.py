"""Тесты модулей. Запуск из корня репозитория: python3 -m unittest (или python3 -m unittest discover -s tests)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # тесты импортируют helpers как верхнеуровневый модуль
