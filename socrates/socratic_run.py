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

"""Running a compiled Socratic plan.

A SocraticPlan (compiler/socratic_logica.py) is compiled from the rules;
what it needs at run time is plain data: the rules as JSON, the members
with their fields and types, the inputs, the strings. SocraticPlan.Data()
gives that dictionary, and DataPlan here runs it: exports the inputs the
engine reads from DuckDB, writes the engine's spec, runs the engine, and
imports what it wrote. A saved plan (logica.py compile) is executed from
the same dictionary without the compiler.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time


class SocratesRunError(Exception):
  """A failure at run time: the message names the plan and the cause."""
  def __init__(self, message, context):
    Exception.__init__(self, message)
    self.context = context


def IsComposite(descriptor):
  return isinstance(descriptor, dict)


def DuckType(descriptor, integral=False):
  """DuckDB type of an engine type descriptor."""
  if descriptor == 'str':
    return 'VARCHAR'
  if isinstance(descriptor, dict) and 'array' in descriptor:
    return DuckType(descriptor['array'], integral) + '[]'
  if isinstance(descriptor, dict) and 'record' in descriptor:
    return 'STRUCT(%s)' % ', '.join(
        '"%s" %s' % (f, DuckType(t, integral))
        for f, t in descriptor['record'].items())
  return 'BIGINT' if integral else 'DOUBLE'


# ============================ Build & load ==============================

def RepoRoot():
  return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def CacheDir():
  root = os.environ.get('XDG_CACHE_HOME')
  root = (os.path.join(os.path.abspath(os.path.expanduser(root)), 'logica')
          if root
          else os.path.join(os.path.expanduser('~'), '.cache', 'logica'))
  digest = hashlib.sha256(RepoRoot().encode('utf-8')).hexdigest()[:12]
  return os.path.join(root, 'socrates', digest)


def OpenMpFlags():
  """Compiler flags for OpenMP where available (Homebrew libomp on macOS)."""
  for prefix in ['/opt/homebrew/opt/libomp', '/usr/local/opt/libomp']:
    if os.path.isfile(os.path.join(prefix, 'include', 'omp.h')):
      return (['-Xpreprocessor', '-fopenmp',
               '-I' + os.path.join(prefix, 'include')],
              ['-L' + os.path.join(prefix, 'lib'), '-lomp'])
  if os.uname().sysname == 'Linux':
    return ['-fopenmp'], ['-fopenmp']
  return [], []


_LIB = None


def LoadLibrary():
  """Builds the socrates executable on first use (or when the source is
  newer). The engine runs as a separate process: an error (or a crash)
  of the engine is an exception here, not the end of the notebook
  kernel."""
  global _LIB
  if _LIB is not None:
    return _LIB
  src = os.path.join(RepoRoot(), 'socrates', 'socrates.cpp')
  header = os.path.join(RepoRoot(), 'socrates', 'functions.h')
  cache = CacheDir()
  try:
    os.makedirs(cache, exist_ok=True)
  except OSError:
    cache = os.path.join(tempfile.gettempdir(), 'logica_socrates')
    os.makedirs(cache, exist_ok=True)
  so = os.path.join(cache, 'socrates')
  if (not os.path.isfile(so) or
      os.path.getmtime(so) < max(os.path.getmtime(src),
                                 os.path.getmtime(header))):
    cflags, ldflags = OpenMpFlags()
    tmp = so + '.tmp.%d' % os.getpid()
    cmd = (['c++', '-O3', '-std=c++17'] + cflags + ['-o', tmp, src] + ldflags)
    try:
      subprocess.check_call(cmd)
    except subprocess.CalledProcessError as e:
      raise RuntimeError('Failed to build Socrates engine: %s' % e)
    os.replace(tmp, so)
  _LIB = so
  return so


# ================================ Run ===================================

class DataPlan(object):
  """A compiled Socratic plan as data, and its run."""

  def __init__(self, data):
    self.data = data
    self.name = data['name']
    self.engine = data['engine']
    self.written_tables = {}

  def Query(self, sql_runner, sql):
    result = sql_runner(sql, self.engine, is_final=True)
    if isinstance(result, tuple):
      header, rows = result
      return list(header), [list(r) for r in rows]
    return list(result.columns), result.values.tolist()

  def Columns(self, sql_runner, table, types=False):
    if types:
      unused, rows = self.Query(sql_runner, 'DESCRIBE %s' % table)
      return [(r[0], r[1]) for r in rows]
    header, unused_rows = self.Query(sql_runner,
                                     'SELECT * FROM %s LIMIT 0' % table)
    return header

  def FieldType(self, relation, field):
    return self.data['field_types'].get(relation, {}).get(str(field), 'any')

  def IsStringColumn(self, relation, field):
    return str(field) in self.data['string_fields'].get(relation, [])

  def Run(self, sql_runner, progress=None):
    d = self.data
    if d.get('abstract'):
      raise SocratesRunError(
          'Socratic recursion of %s reads %s, which is not defined.' % (
              self.name, d['abstract']), self.name)
    verbose = (os.environ.get('SOCRATES_VERBOSE', '').lower()
               not in ('', '0', 'false'))
    timings = {}
    t = time.monotonic()
    lib = LoadLibrary()
    timings['build'] = time.monotonic() - t
    t = time.monotonic()
    workdir = tempfile.mkdtemp(prefix='socrates_')
    relations = {}
    rules = d['rules']
    inputs = d['inputs']
    input_fields = d['input_fields']
    # Strings travel as dictionary ids: one dictionary of every string
    # column of the inputs plus the literals of the rules.
    string_columns = {}  # table -> [column]
    for relation, table in inputs.items():
      for c in self.Columns(sql_runner, table, types=True):
        if c[1] == 'VARCHAR':
          string_columns.setdefault(table, []).append(c[0])
    dictionary = 'socrates_dict_' + self.name
    parts = ['SELECT %s AS s FROM %s' % (c, t)
             for t, cs in string_columns.items() for c in cs]
    parts += ["SELECT '%s' AS s" % v.replace("'", "''")
              for v in sorted(d['strings'])]
    parts = parts or ["SELECT NULL::VARCHAR AS s"]
    sql_runner(
        "CREATE OR REPLACE TABLE %s AS SELECT row_number() OVER (ORDER BY s) "
        "AS id, s FROM (SELECT DISTINCT s FROM (%s) WHERE s IS NOT NULL)" % (
            dictionary, ' UNION ALL '.join(parts)), self.engine, is_final=False)
    ids = {}
    if d['strings']:
      unused, rows = self.Query(sql_runner, 'SELECT s, id FROM %s' % dictionary)
      ids = {str(r[0]): int(r[1]) for r in rows}
    def Encode(node):
      if isinstance(node, dict):
        if 'str' in node:
          return {'const': ids[node['str']]}
        return {k: Encode(v) for k, v in node.items()}
      if isinstance(node, list):
        return [Encode(v) for v in node]
      return node
    rules = Encode(rules)
    # Strings inside composite values are interned by the engine: it
    # receives the dictionary and reports the strings it added.
    dictionary_spec = {'file': os.path.join(workdir, 'dict.csv'),
                       'out': os.path.join(workdir, 'dict_out.csv')}
    sql_runner("COPY (SELECT id, s FROM %s) TO '%s' (HEADER false)" % (
        dictionary, dictionary_spec['file']), self.engine, is_final=False)
    # Inputs: exported as headerless CSV in the column order the rules use.
    for relation, table in inputs.items():
      columns = self.Columns(sql_runner, table)
      has_value = any(a['has_value'] for r in rules for a in r['atoms']
                      if a['rel'] == relation)
      wanted = ['col%d' % f if isinstance(f, int) else f
                for f in input_fields.get(relation, [])]
      width = len(wanted)
      if has_value:
        wanted.append('logica_value')
      missing = [c for c in wanted if c not in columns]
      if missing:
        raise SocratesRunError(
            'Table %s of %s lacks columns %s.' % (table, relation, missing),
            relation)
      strings = set(string_columns.get(table, []))
      fields = list(input_fields.get(relation, []))
      if has_value:
        fields.append('logica_value')
      types = [self.FieldType(relation, f) for f in fields]
      select = ', '.join(
          '(SELECT id FROM %s d WHERE d.s = t.%s)' % (dictionary, c)
          if c in strings else
          'to_json(t.%s)' % c if IsComposite(ty) else 't.%s' % c
          for c, ty in zip(wanted, types))
      path = os.path.join(workdir, relation + '.csv')
      sql_runner("COPY (SELECT %s FROM %s t) TO '%s' (HEADER false)" % (
          select, table, path), self.engine, is_final=False)
      relations[relation] = {'kind': 'input', 'arity': width,
                             'value': has_value, 'file': path,
                             'types': types}
    for relation, (path, width) in d['file_inputs'].items():
      used = max([a['width'] for r in rules for a in r['atoms']
                  if a['rel'] == relation] + [0])
      if width is None:
        width = used
      if used > width or any(a['has_value'] for r in rules
                             for a in r['atoms'] if a['rel'] == relation):
        raise SocratesRunError(
            '%s reads more columns than its file has.' % relation, relation)
      relations[relation] = {'kind': 'input', 'arity': width,
                             'value': False, 'file': path}
    for member in d['members']:
      relations[member['name']] = {
          'kind': 'state', 'arity': member['arity'],
          'value': member['has_value'],
          'aggs': member['aggs'] if member['has_value'] else [],
          'hidden': member['hidden'], 'types': member['types'],
          'stop': member['stop'], 'internal': member['internal'],
          'out': os.path.join(workdir, member['name'] + '.out')}
    timings['export'] = time.monotonic() - t
    t = time.monotonic()
    spec = {'threads': int(d['threads']), 'max_rounds': d['max_rounds'],
            'dictionary': dictionary_spec,
            'epsilon': d['epsilon'], 'order': [m['name'] for m in d['members']],
            'relations': relations, 'rules': rules}
    if os.environ.get('SOCRATES_SPEC_DUMP'):
      with open(os.environ['SOCRATES_SPEC_DUMP'], 'w') as f:
        json.dump(spec, f, indent=1)
    if progress:
      progress('native')
    spec_path = os.path.join(workdir, 'spec.json')
    with open(spec_path, 'w') as f:
      json.dump(spec, f)
    # The engine's trace streams through; otherwise its complaints are
    # collected for the error message.
    tracing = bool(os.environ.get('SOCRATES_TRACE') or
                   os.environ.get('SOCRATES_EXPLAIN'))
    engine = subprocess.Popen([lib, spec_path], stdout=subprocess.PIPE,
                              stderr=None if tracing else subprocess.PIPE,
                              text=True)
    # The engine reports every pass on a line of its own; the stats come
    # last. The display is throttled upstream.
    stats = None
    try:
      for line in engine.stdout:
        if line.startswith('pass '):
          if progress:
            progress(int(line.split()[1]))
        elif line.startswith('{'):
          stats = json.loads(line)
      errors = '' if tracing else engine.stderr.read()
    finally:
      if engine.poll() is None:  # interrupted: the engine goes too
        engine.kill()
        engine.wait()
    if engine.wait() != 0 or stats is None:
      sys.stderr.write(errors)
      message = [l for l in errors.strip().split('\n') if l.strip()]
      raise SocratesRunError('Socrates engine failed on %s: %s' % (
          self.name, message[-1] if message else 'no message'), self.name)
    timings['engine'] = time.monotonic() - t
    t = time.monotonic()
    if os.path.getsize(dictionary_spec['out']) > 0:
      sql_runner("INSERT INTO %s SELECT id, s FROM read_csv('%s', "
                 "header=false, columns={'id': 'BIGINT', 's': 'VARCHAR'})" % (
                     dictionary, dictionary_spec['out']),
                 self.engine, is_final=False)
    for member in d['members']:
      if member['internal']:
        continue
      fields = list(member['fields']) + [
          f for f, i in member['value_columns'] if i == 0]
      columns = ['col%d' % f if isinstance(f, int) else f for f in fields]
      # Whole numbers come back as integers, like the SQL path's;
      # composite values as their DuckDB types.
      integral = (stats.get(member['name'] + '_integral') or
                  [False] * len(fields))
      name = member['diamond_name']
      types = [DuckType(self.FieldType(name, f), whole)
               if IsComposite(self.FieldType(name, f))
               else ('BIGINT' if whole else 'DOUBLE')
               for f, whole in zip(fields, integral)]
      decoded = []
      for c, f in zip(columns, fields):
        if self.IsStringColumn(name, f):
          decoded.append('(SELECT s FROM %s d WHERE d.id = r.%s) AS %s' % (
              dictionary, c, c))
        else:
          decoded.append('r.%s' % c)
      out = relations[member['name']]['out']
      if os.path.getsize(out) == 0:
        # An empty predicate: DuckDB cannot sniff an empty file.
        sql_runner(
            "CREATE OR REPLACE TABLE %s AS SELECT %s "
            "FROM (SELECT %s WHERE false) r" % (
                member['table'], ', '.join(decoded),
                ', '.join("CAST(NULL AS %s) AS %s" % (t, c)
                          for c, t in zip(columns, types))),
            self.engine, is_final=False)
      else:
        sql_runner(
            "CREATE OR REPLACE TABLE %s AS SELECT %s FROM read_csv('%s', "
            "header=false, columns={%s}) r" % (
                member['table'], ', '.join(decoded), out,
                ', '.join("'%s': '%s'" % (c, t)
                          for c, t in zip(columns, types))),
            self.engine, is_final=False)
      self.written_tables[member['name']] = member['table']
    if os.environ.get('SOCRATES_KEEP'):
      sys.stderr.write('socrates: files kept in %s\n' % workdir)
    else:
      for f in os.listdir(workdir):
        os.remove(os.path.join(workdir, f))
      os.rmdir(workdir)
    timings['import'] = time.monotonic() - t
    if verbose:
      sys.stderr.write('socrates %s: %s stages %s\n' % (
          self.name, json.dumps(stats),
          json.dumps({k: round(v, 3) for k, v in timings.items()})))
    return stats
