#!/usr/bin/python
#
# Copyright 2023 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Utility to run pipeline in terminal with ASCII art showing progress.

import json
import os
import sys

if not __package__ or '.' not in __package__:
  from common import concertina_lib
  from tools import plan_exec
  from compiler import universe
  from parser_py import parse
  from common import psql_logica
  from common import sqlite3_logica
  from common import duckdb_logica
  from common import clickhouse_logica
  from compiler import functors
  from compiler import rule_translate
  from type_inference.research import infer
else:
  from ..common import concertina_lib
  from ..tools import plan_exec
  from ..compiler import universe
  from ..parser_py import parse
  from ..common import psql_logica
  from ..common import sqlite3_logica
  from ..common import duckdb_logica
  from ..common import clickhouse_logica
  from ..compiler import functors
  from ..compiler import rule_translate
  from ..type_inference.research import infer


class SqlRunner(object):
  def __init__(self, engine, logic_program=None):
    self.engine = engine
    assert engine in ['sqlite', 'bigquery', 'psql', 'duckdb', 'clickhouse']
    if engine == 'sqlite':
      self.connection = sqlite3_logica.SqliteConnect()
    else:
      self.connection = None
    if engine == 'bigquery':
      # To install:
      # python3 -m pip install google-auth
      from google import auth
      # To authenticate:
      # gcloud auth application-default login --project=${MY_PROJECT}
      credentials, project = auth.default()
    else:
      credentials, project = None, None
    if engine == 'psql':
      self.connection = psql_logica.ConnectToPostgres('environment')
    if engine == 'duckdb':
      self.connection = duckdb_logica.GetConnection(logic_program)
    if engine == 'clickhouse':
      self.connection = clickhouse_logica.ClickHouseConnect(logic_program)
    self.bq_credentials = credentials
    self.bq_project = project
  
  # TODO: Sqlite runner should not be accepting an engine.
  def __call__(self, sql, engine, is_final):
    return RunSQL(sql, engine, self.connection, is_final,
                  self.bq_credentials, self.bq_project)


def RunSQL(sql, engine, connection=None, is_final=False,
           bq_credentials=None, bq_project=None):
  if engine == 'bigquery':
    from google.cloud import bigquery
    client = bigquery.Client(credentials=bq_credentials,
                             project=bq_project)
    df = client.query(sql).to_dataframe()
    # Another way to query BQ:
    # import pandas
    # pandas.read_gbq(sql, project_id=bq_project_id)
    return list(df.columns), [list(r) for _, r in df.iterrows()]
  elif engine == 'psql':
    if is_final:
      cursor = psql_logica.PostgresExecute(sql, connection)
      rows = [list(map(psql_logica.DigestPsqlType, row))
              for row in cursor.fetchall()]
      return [d[0] for d in cursor.description], rows
    else:
      psql_logica.PostgresExecute(sql, connection)
  elif engine == 'sqlite':
    try:
      if is_final:
        cursor = connection.execute(sql)
        header = [d[0] for d in cursor.description]
        rows = cursor.fetchall()
        return header, rows
      else:
        connection.executescript(sql)
    except Exception as e:
      print("\n--- SQL ---")
      print(sql)
      print("Error while executing SQL:\n%s" % e)
      raise e
  elif engine == 'duckdb':
    import duckdb
    if is_final:
      import duckdb
      cur = connection.sql(sql)
      return cur.columns, cur.fetchall()
    else:
      connection.sql(sql)
  elif engine == 'clickhouse':
    if is_final:
      return connection.RunQueryHeaderRows(sql)
    else:
      connection.RunStatement(sql)
    
  else:
    raise Exception('Logica only supports BigQuery, PostgreSQL and SQLite '
                    'for now.')


def Run(filename, predicate_name,
        output_format='artistic_table', display_mode='terminal',
        user_flags=None, rules=None, import_root=None):
  if rules is None:
    try:
      rules = parse.ParseFile(open(filename).read(),
                              import_root=import_root)['rule']
    except parse.ParsingException as parsing_exception:
      parsing_exception.ShowMessage()
      sys.exit(1)


  try:
    program = universe.LogicaProgram(rules, user_flags=user_flags)
    engine = program.annotations.Engine()

    # This is needed to build the program execution.
    unused_sql = program.FormattedPredicateSql(predicate_name)

    (header, rows) = concertina_lib.ExecuteLogicaProgram(
        [program.execution], SqlRunner(engine, logic_program=program), engine,
        display_mode=display_mode)[predicate_name]
  except rule_translate.RuleCompileException as rule_compilation_exception:
    # The display animation lives on stdout, the error on stderr: flush
    # the frames first, so a captured log shows the error last rather
    # than buried under later-flushed frames.
    sys.stdout.flush()
    rule_compilation_exception.ShowMessage()
    sys.exit(1)
  except functors.FunctorError as functor_exception:
    sys.stdout.flush()
    functor_exception.ShowMessage()
    sys.exit(1)
  except infer.TypeErrorCaughtException as type_error_exception:
    sys.stdout.flush()
    type_error_exception.ShowMessage()
    sys.exit(1)

  if output_format == 'artistic_table':
    artistic_table = sqlite3_logica.ArtisticTable(header, rows)
    return artistic_table
  elif output_format == 'header_rows':
    return header, rows
  else:
    assert False, 'Unknown output format: %s' % output_format


def Compile(filename, predicate_name, out, user_flags=None, rules=None,
            import_root=None):
  """Compiles the program once and saves its concertina as JSON.

  The stages with their SQL, the iterations, a socratic plan as data.
  Execute() runs the file without the compiler, so that a run costs what
  the evaluation costs."""
  if rules is None:
    try:
      rules = parse.ParseFile(open(filename).read(),
                              import_root=import_root)['rule']
    except parse.ParsingException as parsing_exception:
      parsing_exception.ShowMessage()
      sys.exit(1)
  try:
    program = universe.LogicaProgram(rules, user_flags=user_flags)
    engine = program.annotations.Engine()
    # This is needed to build the program execution.
    unused_sql = program.FormattedPredicateSql(predicate_name)
    config, preambles, iterations, final_predicates = (
        concertina_lib.BuildConcertina([program.execution], engine))
  except rule_translate.RuleCompileException as rule_compilation_exception:
    rule_compilation_exception.ShowMessage()
    sys.exit(1)
  except functors.FunctorError as functor_exception:
    functor_exception.ShowMessage()
    sys.exit(1)
  except infer.TypeErrorCaughtException as type_error_exception:
    type_error_exception.ShowMessage()
    sys.exit(1)
  saved_iterations = {}
  for name, iteration in iterations.items():
    iteration = dict(iteration)
    if iteration.get('plan') is not None:
      iteration['plan'] = iteration['plan'].Data()
    saved_iterations[name] = iteration
  with open(out, 'w') as f:
    json.dump({'engine': engine, 'predicate': predicate_name,
               'config': config, 'preambles': sorted(preambles),
               'iterations': saved_iterations,
               'final_predicates': sorted(final_predicates)}, f)


def Execute(path, output_format='artistic_table'):
  """Runs a plan saved by Compile() and returns the result."""
  header, rows = plan_exec.Exec(path)
  if output_format == 'artistic_table':
    return sqlite3_logica.ArtisticTable(header, rows)
  return header, rows


def RunMany(filename, predicate_names,
            output_format='artistic_table', display_mode='terminal',
            user_flags=None, rules=None, import_root=None):
  if rules is None:
    try:
      rules = parse.ParseFile(open(filename).read(),
                              import_root=import_root)['rule']
    except parse.ParsingException as parsing_exception:
      parsing_exception.ShowMessage()
      sys.exit(1)

  try:
    program = universe.LogicaProgram(rules, user_flags=user_flags)
    engine = program.annotations.Engine()

    executions = []
    for predicate_name in predicate_names:
      # This is needed to build the program execution.
      unused_sql = program.FormattedPredicateSql(predicate_name)
      executions.append(program.execution)

    results = concertina_lib.ExecuteLogicaProgram(
        executions, SqlRunner(engine, logic_program=program), engine,
        display_mode=display_mode)
  except rule_translate.RuleCompileException as rule_compilation_exception:
    # The display animation lives on stdout, the error on stderr: flush
    # the frames first, so a captured log shows the error last rather
    # than buried under later-flushed frames.
    sys.stdout.flush()
    rule_compilation_exception.ShowMessage()
    sys.exit(1)
  except functors.FunctorError as functor_exception:
    sys.stdout.flush()
    functor_exception.ShowMessage()
    sys.exit(1)
  except infer.TypeErrorCaughtException as type_error_exception:
    sys.stdout.flush()
    type_error_exception.ShowMessage()
    sys.exit(1)

  if output_format == 'artistic_table':
    artistic_tables = {}
    for predicate_name in predicate_names:
      (header, rows) = results[predicate_name]
      artistic_table = sqlite3_logica.ArtisticTable(header, rows)
      artistic_tables[predicate_name] = artistic_table
    return artistic_tables
  elif output_format == 'header_rows':
    return results
  else:
    assert False, 'Unknown output format: %s' % output_format