#!/usr/bin/env bash
# Repository hygiene gate: keeps secrets, private material and clutter out of Git.
#
#   scripts/check-hygiene.sh --staged             # pre-commit: staged files and added lines
#   scripts/check-hygiene.sh --message FILE       # commit-msg: the commit message
#   scripts/check-hygiene.sh --range REV...       # pre-push / CI: every commit in a rev-list range
#   scripts/check-hygiene.sh --all                # the whole tracked tree
#
# Findings name the file and the rule, never the matched value.
# Optional local denylist (never committed, lives inside .git/):
#   $(git rev-parse --git-path info/hygiene-denylist)
#   one case-insensitive ERE per line: personal email, real name, home path, lab IPs...
set -uo pipefail
shopt -s lastpipe   # the last command of a pipeline runs in this shell, so err() can set $fail
export LC_ALL=C.UTF-8

MAX_KB=${HYGIENE_MAX_KB:-1024}
ALLOWED_EMAIL_RE='@users\.noreply\.github\.com$|^noreply@github\.com$'
DENYLIST=$(git rev-parse --git-path info/hygiene-denylist)
fail=0

err() { printf 'hygiene: %s\n' "$*" >&2; fail=1; }

# --- Rules ------------------------------------------------------------------
# Paths that must never be committed (case-insensitive ERE).
FORBIDDEN_PATHS='(^|/)docs/roadmap(/|$)'
FORBIDDEN_PATHS+='|(^|/)\.claude/|(^|/)CLAUDE\.local\.md$'
FORBIDDEN_PATHS+='|(^|/)\.env(\.|$)'
FORBIDDEN_PATHS+='|\.(key|pem|p12|pfx|jks|kdbx)$|(^|/)id_(rsa|dsa|ecdsa|ed25519)'
FORBIDDEN_PATHS+='|kubeconfig|(^|/)\.kube/'
FORBIDDEN_PATHS+='|(^|/)secrets?\.ya?ml$'
FORBIDDEN_PATHS+='|\.tfstate(\.|$)|(^|/)\.terraform/|\.tfvars$'
FORBIDDEN_PATHS+='|:Zone\.Identifier$'
FORBIDDEN_PATHS+='|(^|/)(__pycache__|venv|\.venv|node_modules)/'
FORBIDDEN_PATHS+='|\.(pyc|log|bak|orig|tmp|swp)$'
FORBIDDEN_PATHS+='|\.(pdf|docx?|xlsx?|pptx?|odt)$'
FORBIDDEN_PATHS+='|(^|/)(scratch|tmp)/'
FORBIDDEN_PATHS+='| - (copia|cópia|copy)|copy of '
# Exceptions to the list above: committed templates.
ALLOWED_PATHS='\.example$'

# Secret formats (name=ERE).
SECRET_PATTERNS=(
  'Google API key=AIza[0-9A-Za-z_-]{35}'
  'Anthropic API key=sk-ant-[A-Za-z0-9_-]{20,}'
  'OpenAI API key=sk-(proj-|svcacct-)?[A-Za-z0-9_-]{20,}'
  'GitHub token=(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,}'
  'AWS access key=(AKIA|ASIA)[0-9A-Z]{16}'
  'private key=-----BEGIN ([A-Z]+ )*PRIVATE KEY-----'
  'Slack token=xox[abprs]-[A-Za-z0-9-]{10,}'
  'JWT=eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.'
  'kubeconfig credential=(client-key-data|client-certificate-data|token):[[:space:]]*[A-Za-z0-9+/=._-]{40,}'
)

# Conventional Commits subject, at most 72 characters.
SUBJECT_RE='^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(\([a-z0-9._/-]+\))?!?: [^ ]'
SUBJECT_EXEMPT_RE='^(Merge |Revert "|(fixup|squash|amend)! )'
NON_ENGLISH_RE='[áàâãäéèêëíìîïóòôõöúùûüçñÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇÑ]'
# AI tools must never be credited as authors or co-authors (case-insensitive).
AI_AUTHOR_RE='claude|anthropic|openai|chatgpt|copilot|codex|gemini|cursor'
AI_TRAILER_RE='^[[:space:]]*co-authored-by:.*('"$AI_AUTHOR_RE"')|generated (with|by) \[?(claude|chatgpt|copilot|codex|cursor)'

# --- Checks -----------------------------------------------------------------
denylist_patterns() { [ -s "$DENYLIST" ] && grep -vE '^[[:space:]]*(#|$)' "$DENYLIST"; }

check_paths() {  # stdin: one path per line
  local p
  while IFS= read -r p; do
    [ -z "$p" ] && continue
    if printf '%s\n' "$p" | grep -qEi -- "$FORBIDDEN_PATHS" &&
       ! printf '%s\n' "$p" | grep -qEi -- "$ALLOWED_PATHS"; then
      err "forbidden path: $p"
    fi
    if [ -n "$(denylist_patterns)" ] && printf '%s\n' "$p" | grep -qEi -f <(denylist_patterns); then
      err "path matches the local denylist: $p"
    fi
  done
}

check_sizes() {  # stdin: "<blob-sha> <path>" lines
  local size path
  git cat-file --batch-check='%(objectsize) %(rest)' |
    while read -r size path; do
      [ "$size" -gt $((MAX_KB * 1024)) ] && echo "$path ($((size / 1024)) KiB)"
    done | while IFS= read -r line; do err "file larger than ${MAX_KB} KiB: $line"; done
}

check_text() {  # stdin: "<path>\t<added line>" lines; $1 = what is being scanned
  local data entry name re hits f
  data=$(cat)
  [ -z "$data" ] && return 0
  for entry in "${SECRET_PATTERNS[@]}"; do
    name=${entry%%=*}; re=${entry#*=}
    hits=$(printf '%s\n' "$data" | grep -E -- "$re" | cut -f1 | sort -u)
    while IFS= read -r f; do [ -n "$f" ] && err "possible $name in $1 ${f}"; done <<<"$hits"
  done
  if [ -n "$(denylist_patterns)" ]; then
    hits=$(printf '%s\n' "$data" | grep -Ei -f <(denylist_patterns) | cut -f1 | sort -u)
    while IFS= read -r f; do [ -n "$f" ] && err "local-denylist string in $1 ${f}"; done <<<"$hits"
  fi
}

added_lines() {  # stdin: unified diff; stdout: "<path>\t<added line>"
  awk '/^\+\+\+ /{f=substr($0,5); sub(/^b\//,"",f); next} /^\+/{print f "\t" substr($0,2)}'
}

check_email() {  # $1 = email, $2 = role
  printf '%s\n' "$1" | grep -qE -- "$ALLOWED_EMAIL_RE" ||
    err "$2 email is not a GitHub noreply address (set: git config user.email <id>+<user>@users.noreply.github.com)"
}

check_identity() {  # $1 = "name <email>", $2 = role
  printf '%s\n' "$1" | grep -qEi -- "$AI_AUTHOR_RE" &&
    err "$2 is an AI tool; commits must be authored by a person"
}

check_message() {  # $1 = message text, $2 = label
  local subject
  subject=$(printf '%s\n' "$1" | grep -vE '^#' | grep -m1 -vE '^[[:space:]]*$')
  if ! printf '%s\n' "$subject" | grep -qE -- "$SUBJECT_EXEMPT_RE"; then
    printf '%s\n' "$subject" | grep -qE -- "$SUBJECT_RE" ||
      err "$2: subject must follow Conventional Commits, e.g. 'feat(api): add rate limiting'"
    [ "${#subject}" -le 72 ] || err "$2: subject longer than 72 characters"
  fi
  printf '%s\n' "$1" | grep -vE '^#' | grep -qE -- "$NON_ENGLISH_RE" &&
    err "$2: write commit messages in English"
  printf '%s\n' "$1" | grep -vE '^#' | grep -qEi -- "$AI_TRAILER_RE" &&
    err "$2: remove the AI co-author/attribution line (AI tools are never credited in commits)"
  printf '%s\n' "$1" | grep -vE '^#' | sed "s|^|$2 message\t|" | check_text "commit"
}

# --- Modes ------------------------------------------------------------------
case "${1:-}" in
  --staged)
    git diff --cached --name-only --diff-filter=ACMR | check_paths
    git diff --cached --name-only --diff-filter=ACMR -z |
      xargs -0r git ls-files -s -- | awk -F'\t' '{split($1,m," "); print m[2] " " $2}' | check_sizes
    git diff --cached --diff-filter=ACMR -U0 --no-color --no-ext-diff | added_lines | check_text "staged"
    check_email "$(git var GIT_AUTHOR_IDENT | sed 's/.*<\(.*\)>.*/\1/')" "author"
    check_email "$(git var GIT_COMMITTER_IDENT | sed 's/.*<\(.*\)>.*/\1/')" "committer"
    check_identity "$(git var GIT_AUTHOR_IDENT | sed 's/ [0-9]* [-+][0-9]*$//')" "author"
    check_identity "$(git var GIT_COMMITTER_IDENT | sed 's/ [0-9]* [-+][0-9]*$//')" "committer"
    ;;
  --message)
    [ -f "${2:-}" ] || { echo "usage: $0 --message FILE" >&2; exit 2; }
    check_message "$(cat "$2")" "commit"
    ;;
  --range)
    shift; [ $# -gt 0 ] || { echo "usage: $0 --range REV..." >&2; exit 2; }
    git log --format= --name-only --diff-filter=ACMR "$@" | sort -u | check_paths
    git log --format= --raw --no-abbrev --diff-filter=ACMR "$@" |
      awk -F'\t' '/^:/{split($1,m," "); print m[4] " " $2}' | check_sizes
    git log --format= -p -U0 --no-color --no-ext-diff --diff-filter=ACMR "$@" | added_lines | check_text "history"
    while IFS=$'\t' read -r sha ae ce an cn; do
      check_email "$ae" "author of ${sha:0:7}"
      check_email "$ce" "committer of ${sha:0:7}"
      check_identity "$an <$ae>" "author of ${sha:0:7}"
      check_identity "$cn <$ce>" "committer of ${sha:0:7}"
      check_message "$(git log -1 --format=%B "$sha")" "${sha:0:7}"
    done < <(git log --format='%H%x09%ae%x09%ce%x09%an%x09%cn' "$@")
    ;;
  --all)
    git ls-files | check_paths
    git ls-files -s | awk -F'\t' '{split($1,m," "); print m[2] " " $2}' | check_sizes
    for entry in "${SECRET_PATTERNS[@]}"; do
      git grep -I -l -E -e "${entry#*=}" | while IFS= read -r f; do err "possible ${entry%%=*} in tree $f"; done
    done
    if [ -n "$(denylist_patterns)" ]; then
      git grep -I -l -i -E -f <(denylist_patterns) | while IFS= read -r f; do err "local-denylist string in tree $f"; done
    fi
    ;;
  *)
    sed -n '2,12p' "$0"; exit 2
    ;;
esac

if [ "$fail" -ne 0 ]; then
  cat >&2 <<'EOF'
hygiene: BLOCKED. Remove the file or value (unstage it, move it to an ignored path,
hygiene: rotate a leaked key). A real false positive is fixed by changing
hygiene: scripts/check-hygiene.sh in its own reviewed commit, never with --no-verify.
EOF
  exit 1
fi
echo "hygiene: OK"
