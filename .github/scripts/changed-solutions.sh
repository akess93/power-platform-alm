#!/usr/bin/env bash
# Skriver ut en JSON-lista med lösningsnamn till $GITHUB_OUTPUT (solutions=[...]).
#  - INPUT_SOLUTION satt  -> bara den lösningen
#  - BASE_SHA satt         -> lösningar som ändrats sedan BASE_SHA
#  - annars                -> alla lösningar i solutions/
# En lösning räknas bara om solutions/<namn>/src/Other/Solution.xml finns.
set -euo pipefail

all_solutions() {
  for f in solutions/*/src/Other/Solution.xml; do
    [ -e "$f" ] || continue
    echo "$f" | cut -d/ -f2
  done
}

if [ -n "${INPUT_SOLUTION:-}" ]; then
  names="$INPUT_SOLUTION"
elif [ -n "${BASE_SHA:-}" ] && [ "${BASE_SHA}" != "0000000000000000000000000000000000000000" ] \
     && git cat-file -e "${BASE_SHA}^{commit}" 2>/dev/null; then
  names=$(git diff --name-only "$BASE_SHA" HEAD -- solutions/ | cut -d/ -f2 | sort -u)
else
  names=$(all_solutions)
fi

valid=()
for n in $names; do
  if [ -f "solutions/$n/src/Other/Solution.xml" ]; then
    valid+=("$n")
  fi
done

if [ ${#valid[@]} -eq 0 ]; then
  json="[]"
else
  json=$(printf '%s\n' "${valid[@]}" | jq -R . | jq -cs .)
fi
echo "Solutions: $json"
echo "solutions=$json" >> "${GITHUB_OUTPUT:-/dev/stdout}"
