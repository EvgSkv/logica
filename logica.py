#!/usr/bin/python
#
# Copyright 2020 Google LLC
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

"""Logica command-line tool.

Example usage:

python3 logica.py - run Grandparent <<<'
Parent(parent: "Shmi Skywalker", child: "Anakin Skywalker");
Parent(parent: "Anakin Skywalker", child: "Luke Skywalker");
Grandparent(grandparent:, grandchild:) :-
  Parent(parent: grandparent, child: x),
  Parent(parent: x, child: grandchild);
'

"""

from __future__ import absolute_import
from __future__ import division
from __future__ import print_function

import getopt
import json
import os
import subprocess
import sys

# We are doing this 'if' to allow usage of the code as package and as a
# script.
if __name__ == '__main__' and not __package__:
  from common import color
  from common import sqlite3_logica
  from common import clickhouse_logica
  from common import clingo_logica
  from common import duckdb_logica
  from compiler import functors
  from compiler import rule_translate
  from compiler import universe
  from parser_py import parse
  from type_inference.research import infer
  from type_inference import type_retrieval_service_discovery
  from tools import proposition_repl
  from tools import tranc
  from tools import build_extension
else:
  from .common import color
  from .common import sqlite3_logica
  from .common import clickhouse_logica
  from .common import clingo_logica
  from .common import duckdb_logica
  from .compiler import functors
  from .compiler import rule_translate
  from .compiler import universe
  from .parser_py import parse
  from .type_inference.research import infer
  from .type_inference import type_retrieval_service_discovery
  from .tools import proposition_repl
  from .tools import tranc
  from .tools import build_extension


def ReadUserFlags(rules, argv):
  """Reading logic program flags provided by the user."""
  def Error(msg):
    print(color.Format('[ {error}Error{end} ] {msg}', {'msg': msg}))
    sys.exit(1)

  annotations = universe.Annotations.ExtractAnnotations(
      rules, restrict_to=['@DefineFlag'])
  defined_flags = annotations['@DefineFlag'].keys()
  try:
    p = getopt.getopt(argv, '', ['%s=' % f for f in defined_flags])
  except getopt.GetoptError as e:
    Error(str(e))

  if p[1]:
    Error('Undefined command arguments: %s' % p[1])

    sys.exit(1)
  user_flags = {k[2:]: v for k, v in p[0]}
  return user_flags


def GetImportRoot():
  """Parses LOGICAPATH environment variable."""
  import_root_env = os.environ.get('LOGICAPATH')
  if not import_root_env:
    return None
  roots = import_root_env.split(':')
  if len(roots) > 1:
    return roots
  else:
    return import_root_env


def GetTrinoParameters(a):
  boolean_parameters = [
    "debug", "disable-compression", "ignore-errors",
    "insecure", "krb5-disable-remote-service-hostname-canonicalization",
    "password", "progress"]
  parameters = [
    "access-token", "catalog", "client-info", "client-request-timeout",
    "client-tags", "execute", "external-authentication",
    "extra-credential", "http-proxy", "keystore-password",
    "keystore-path", "keystore-type", "krb5-config-path",
    "krb5-credential-cache-path", "krb5-keytab-path",
    "krb5-principal", "krb5-remote-service-name",
    "krb5-service-principal-pattern", "log-levels-file",
    "resource-estimate", "schema", "server", "session",
    "session-user", "socks-proxy", "source", "timezone", "trace-token",
    "truststore-password", "truststore-path", "truststore-type", "user"]
  boolean_params = ["--%s" % p for p in boolean_parameters
    if (p in a and type(a.get(p)) == bool and a.get(p))]
  params = ["--%s=%s" % (p, a.get(p)) for p in parameters if p in a]
  if "catalog" not in a:
    params.append("--catalog=memory")
  return boolean_params + params


def main(argv):
  if len(argv) <= 1 or argv[1] == 'help':
    print('Usage:')
    print('  logica <l file> <command> <predicate name> [flags]')
    print('  Commands are:')
    print('    print: prints the StandardSQL query for the predicate.')
    print('    run: runs the predicate, prints the result.')
    print('    run_to_csv: runs the predicate, prints the result as csv.')
    print('    compile: compiles the predicate into a plan file (JSON), '
          'to be executed without the compiler.')
    print('    execute: runs a compiled plan file, prints the result; '
          'usage: logica <plan.json> execute')
    print('    run_raw_sql: runs the StandardSQL query of the predicate '
          'as-is.')
    print('    run_raw_sql_to_csv: runs the StandardSQL query of the '
          'predicate as-is, prints the result as csv.')

    print('')
    print('')
    print('Example:')
    print('  python3 logica.py - run GoodIdea <<<\' '
          'GoodIdea(snack: "carrots")\'')
    return 1

  if len(argv) == 3 and argv[2] in ['parse', 'infer_types', 'show_signatures',
                                    'execute',
                                    'propositional_playground',
                                    'trancpy', 'trancpy_run',
                                    'build_extension',
                                    'install_extension']:
    pass  # compile needs just 2 actual arguments.
  else:
    if len(argv) < 4:
      print('Not enough arguments. Run \'logica help\' for help.',
            file=sys.stderr)
      return 1
    predicates = argv[3]

  if argv[1] == '-':
    filename = '/dev/stdin'
  else:
    filename = argv[1]

  command = argv[2]

  commands = ['parse', 'print', 'run', 'run_to_csv', 'run_raw_sql',
              'compile', 'execute',
              'run_raw_sql_to_csv', 'run_in_terminal',
              'infer_types', 'show_signatures', 'build_schema',
              'propositional_playground', 'print_clingo', 'run_clingo',
              'trancpy', 'trancpy_run', 'build_extension',
              'install_extension', 'tensor_diagnostics']

  if command not in commands:
    print(color.Format('Unknown command {warning}{command}{end}. '
                       'Available commands: {commands}.',
                       dict(command=command, commands=', '.join(commands))))
    return 1
  if not os.path.exists(filename):
    print('File not found: %s' % filename, file=sys.stderr)
    return 1

  # This has to be before reading program.
  if command == 'run_in_terminal':
    if __name__ == '__main__' and not __package__:
      from tools import run_in_terminal
    else:
      from .tools import run_in_terminal
    if ',' in predicates:
      artistic_tables = run_in_terminal.RunMany(filename, predicates.split(','))
      for name, table in artistic_tables.items():
        k = len(table.split('\n')[0]) - 4 - len(name)
        n = k // 2
        m = k - n
        print(f'|{"=" * n} %s {"=" * m}|' % name)
        print(table)
    else:
      artistic_table = run_in_terminal.Run(filename, predicates)
      print(artistic_table)
    return

  # How the predicates of a recursive component behave as tensors in
  # neural execution: the component's plan prints the report instead of
  # iterating; the predicate's (empty) result is discarded.
  if command == 'tensor_diagnostics':
    os.environ['LOGICA_TENSOR_DIAGNOSTICS'] = predicates
    if __name__ == '__main__' and not __package__:
      from tools import run_in_terminal
    else:
      from .tools import run_in_terminal
    run_in_terminal.Run(filename, predicates,
                        output_format='header_rows',
                        display_mode='silent')
    return

  if command == 'compile' or command == 'execute':
    if __name__ == '__main__' and not __package__:
      from tools import run_in_terminal
    else:
      from .tools import run_in_terminal
    if command == 'execute':
      print(run_in_terminal.Execute(filename), flush=True)
      return
    if len(argv) < 5:
      print('Usage: logica <l file> compile <predicate name> <out.json>',
            file=sys.stderr)
      return 1
    try:
      parsed_rules = parse.ParseFile(open(filename).read(),
                                     import_root=GetImportRoot())['rule']
    except parse.ParsingException as parsing_exception:
      parsing_exception.ShowMessage()
      sys.exit(1)
    run_in_terminal.Compile(filename, predicates, argv[4],
                            user_flags=ReadUserFlags(parsed_rules, argv[5:]),
                            rules=parsed_rules)
    return

  # Like run_in_terminal, but only the result is printed.
  if command == 'run' or command == 'run_to_csv':
    if __name__ == '__main__' and not __package__:
      from tools import run_in_terminal
    else:
      from .tools import run_in_terminal
    try:
      parsed_rules = parse.ParseFile(open(filename).read(),
                                     import_root=GetImportRoot())['rule']
    except parse.ParsingException as parsing_exception:
      parsing_exception.ShowMessage()
      sys.exit(1)
    user_flags = ReadUserFlags(parsed_rules, argv[4:])
    output_format = ('header_rows' if command == 'run_to_csv'
                     else 'artistic_table')
    predicates_list = predicates.split(',')
    if len(predicates_list) > 1:
      results = run_in_terminal.RunMany(filename, predicates_list,
                                        output_format=output_format,
                                        display_mode='silent',
                                        user_flags=user_flags,
                                        rules=parsed_rules)
    else:
      results = {predicates: run_in_terminal.Run(filename, predicates,
                                                 output_format=output_format,
                                                 display_mode='silent',
                                                 user_flags=user_flags,
                                                 rules=parsed_rules)}
    for predicate_name in predicates_list:
      if command == 'run_to_csv':
        header, rows = results[predicate_name]
        print(sqlite3_logica.Csv(header, rows), flush=True)
      else:
        print(results[predicate_name], flush=True)
    return

  if command == 'trancpy':
    exe_path = filename.removesuffix('.py')
    tranc.CompileTo(tranc.transpile(open(filename).read()), exe_path)
    return

  if command == 'trancpy_run':
    tranc.CompileAndRun(tranc.transpile(open(filename).read()))
    return

  if command == 'build_extension':
    build_extension.BuildExtension(filename)
    return

  if command == 'install_extension':
    build_extension.BuildExtension(filename, install=True)
    return

  program_text = open(filename).read()

  try:
    parsed_rules = parse.ParseFile(program_text,
                                   import_root=GetImportRoot())['rule']
  except parse.ParsingException as parsing_exception:
    parsing_exception.ShowMessage()
    sys.exit(1)

  if command == 'propositional_playground':
    proposition_repl.Repl(program_text)
    return

  if command == 'parse':
    # Minimal indentation for better readability of deep objects.
    print(json.dumps(parsed_rules, sort_keys=True, indent=' '))
    return 0

  if command == 'infer_types':
    # This disallows getting types of program with type errors.
    # logic_program = universe.LogicaProgram(parsed_rules)
    # Dialect mostly doesn't matter for inference itself, but it does matter
    # for dialect-specific type renderings stored in the syntax tree.
    annotations = universe.Annotations(parsed_rules, user_flags={})
    typing_engine = infer.TypesInferenceEngine(parsed_rules, annotations.Engine())
    typing_engine.InferTypes()
    # print(parsed_rules)
    print(json.dumps(parsed_rules, sort_keys=True, indent=' '))
    return 0

  if command == 'show_signatures':
    try:
      logic_program = universe.LogicaProgram(parsed_rules)
      if not logic_program.typing_engine:
        logic_program.RunTypechecker()
    except infer.TypeErrorCaughtException as type_error_exception:
      print(logic_program.typing_engine.ShowPredicateTypes())
      type_error_exception.ShowMessage()
      return 1
    print(logic_program.typing_engine.ShowPredicateTypes())
    return 0

  predicates_list = predicates.split(',')

  user_flags = ReadUserFlags(parsed_rules, argv[4:])

  if command == 'build_schema':
    logic_program = universe.LogicaProgram(parsed_rules, user_flags=user_flags)
    engine = logic_program.annotations.Engine()
    type_retrieval_service = type_retrieval_service_discovery\
      .get_type_retrieval_service(engine, parsed_rules, predicates_list)
    type_retrieval_service.RetrieveTypes(filename)
    return 0

  if command == 'print_clingo':
    print(clingo_logica.Klingon(parsed_rules, predicates_list))
    return 0

  if command == 'run_clingo':
    print(clingo_logica.RenderKlingon(
        clingo_logica.RunClingo(
            clingo_logica.Klingon(parsed_rules, predicates_list))))
    return 0

  for predicate in predicates_list:
    try:
      logic_program = universe.LogicaProgram(
          parsed_rules, user_flags=user_flags)
      formatted_sql = logic_program.FormattedPredicateSql(predicate)
      preamble = logic_program.execution.preamble
      defines_and_exports = logic_program.execution.defines_and_exports
      main_predicate_sql = logic_program.execution.main_predicate_sql
    except rule_translate.RuleCompileException as rule_compilation_exception:
      rule_compilation_exception.ShowMessage()
      sys.exit(1)
    except functors.FunctorError as functor_exception:
      functor_exception.ShowMessage()
      sys.exit(1)
    except infer.TypeErrorCaughtException as type_error_exception:
      type_error_exception.ShowMessage()
      sys.exit(1)
    except parse.ParsingException as parsing_exception:
      parsing_exception.ShowMessage()
      sys.exit(1)

    if command == 'print':
      if logic_program.execution.iterations:
        print('SELECT Error("This program requires iteration '
              'via Concertina engine.");')
      print(formatted_sql)

    engine = logic_program.annotations.Engine()

    if command == 'run_raw_sql' or command == 'run_raw_sql_to_csv':
      if logic_program.execution.iterations:
        print(color.Format(
            '[ {error}Error{end} ] This program requires iteration via '
            'Concertina engine. Use the {warning}run{end} or '
            '{warning}run_to_csv{end} command.'))
        sys.exit(1)
      # We should split and move this logic to dialects.
      if engine == 'bigquery':
        output_format = ('csv' if command == 'run_raw_sql_to_csv'
                         else 'pretty')
        p = subprocess.Popen(['bq', 'query',
                              '--use_legacy_sql=false',
                              '--format=%s' % output_format],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        o, _ = p.communicate(formatted_sql.encode())
      elif engine == 'sqlite':
        # TODO: Make multi-statement scripts work.
        format = ('artistictable' if command == 'run_raw_sql' else 'csv')
        statements_to_execute = (
          [preamble] + defines_and_exports + [main_predicate_sql])
        o = sqlite3_logica.RunSqlScript(statements_to_execute,
                                        format).encode()
      elif engine == 'duckdb':
        connection = duckdb_logica.GetConnection(logic_program)
        cur = connection.sql(formatted_sql)
        formatter = (sqlite3_logica.ArtisticTable
                     if command == 'run_raw_sql'
                     else sqlite3_logica.Csv)
        o = formatter(cur.columns,
                      cur.fetchall()).encode()
      elif engine == 'psql':
        connection_str = os.environ.get('LOGICA_PSQL_CONNECTION')
        if connection_str:
          connection_str = os.environ.get('LOGICA_PSQL_CONNECTION')
          import psycopg2
          from common import psql_logica
          connection = psycopg2.connect(connection_str)
          cursor = psql_logica.PostgresExecute(formatted_sql, connection)
          rows = [list(map(psql_logica.DigestPsqlType, row))
              
                  for row in cursor.fetchall()]
          o = sqlite3_logica.ArtisticTable([d[0] for d in cursor.description],
                                           rows).encode()
        else:
          p = subprocess.Popen(['psql', '--quiet'] +
                              (['--csv']
                               if command == 'run_raw_sql_to_csv' else []),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
          commands = []
          o, _ = p.communicate(
              '\n'.join(commands + [formatted_sql]).encode())
      elif engine == 'trino':
        a = logic_program.annotations.annotations['@Engine']['trino']
        params = GetTrinoParameters(a)
        p = subprocess.Popen(['trino'] + params +
                             (['--output-format=CSV_HEADER_UNQUOTED']
                              if command == 'run_raw_sql_to_csv' else
                              ['--output-format=ALIGNED']),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        o, _ = p.communicate(formatted_sql.encode())
      elif engine == 'clickhouse':
        engine_settings = {}
        if ('@Engine' in logic_program.annotations.annotations and
            'clickhouse' in logic_program.annotations.annotations['@Engine']):
          engine_settings = logic_program.annotations.annotations['@Engine']['clickhouse']
        output_format = ('csv' if command == 'run_raw_sql_to_csv'
                         else 'pretty')
        try:
          o = clickhouse_logica.RunQueryCli(
              formatted_sql,
              output_format=output_format,
              engine_settings=engine_settings)
        except clickhouse_logica.ClickHouseCliError as e:
          print(str(e))
          sys.exit(1)
      elif engine == 'presto':
        a = logic_program.annotations.annotations['@Engine']['presto']
        catalog = a.get('catalog', 'memory')
        server = a.get('server', 'localhost:8080')
        p = subprocess.Popen(['presto',
                              '--catalog=%s' % catalog,
                              '--server=%s' % server,
                              '--file=/dev/stdin'] +
                             (['--output-format=CSV_HEADER_UNQUOTED']
                              if command == 'run_raw_sql_to_csv' else
                              ['--output-format=ALIGNED']),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        o, _ = p.communicate(formatted_sql.encode())
      else:
        assert False, 'Unknown engine: %s' % engine
      try:
          print(o.decode(), flush=True)
      except BrokenPipeError:
          pass


def run_main():
  """Run main function with system arguments."""
  main(sys.argv)


if __name__ == '__main__':
  main(sys.argv)
