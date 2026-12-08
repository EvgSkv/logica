#!/usr/bin/python
#
# Copyright 2026 Logica Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Executing a compiled Logica program saved as JSON (logica.py compile).

The file holds the concertina: its stages with their SQL, the preambles,
the iterations, and for a socratic iteration the plan as data. Running
it needs a database connection and the Socrates engine, not the
compiler, so a run costs what the evaluation costs.
"""

import json

if '.' not in __package__:
  from common import concertina_lib
  from common import duckdb_logica
  from socrates import socratic_run
  from common import sqlite3_logica
else:
  from ..common import concertina_lib
  from ..common import duckdb_logica
  from ..socrates import socratic_run
  from ..common import sqlite3_logica


class SqlRunner(object):
  """Runs SQL on DuckDB or SQLite, the engines a saved plan supports."""

  def __init__(self, engine):
    assert engine in ('duckdb', 'sqlite'), engine
    self.engine = engine
    if engine == 'duckdb':
      self.connection = duckdb_logica.GetConnection(None)
    else:
      self.connection = sqlite3_logica.SqliteConnect()

  def __call__(self, sql, engine, is_final):
    if self.engine == 'duckdb':
      if is_final:
        cur = self.connection.sql(sql)
        return cur.columns, cur.fetchall()
      self.connection.sql(sql)
    else:
      if is_final:
        cursor = self.connection.execute(sql)
        return [d[0] for d in cursor.description], cursor.fetchall()
      self.connection.executescript(sql)


def Load(path):
  with open(path) as f:
    saved = json.load(f)
  iterations = {}
  for name, iteration in saved['iterations'].items():
    iteration = dict(iteration)
    if iteration.get('plan') is not None:
      iteration['plan'] = socratic_run.DataPlan(iteration['plan'])
    iterations[name] = iteration
  saved['iterations'] = iterations
  return saved


def Exec(path):
  """Runs a saved program; returns (header, rows) of its predicate."""
  saved = Load(path)
  runner = SqlRunner(saved['engine'])
  return concertina_lib.ExecuteConcertina(
      saved['config'], set(saved['preambles']), saved['iterations'],
      set(saved['final_predicates']), runner, saved['engine'],
      display_mode='silent')[saved['predicate']]
