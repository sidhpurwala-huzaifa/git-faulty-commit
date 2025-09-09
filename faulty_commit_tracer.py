#!/usr/bin/env python3
import argparse
import dataclasses
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from git import Repo
import git.exc as git_exc


class GitCommandError(RuntimeError):
	pass


@dataclass
class CommitInfo:
	sha: str
	author_name: str
	author_email: str
	author_date_iso: str
	tag: Optional[str]
	subject: Optional[str]


@dataclass
class RemovedRange:
	file_path_in_parent: str
	start_line_in_parent: int
	end_line_in_parent: int


@dataclass
class DiffBlock:
	file_path_in_parent: str
	a_start: int
	a_end: int
	b_start: int
	b_end: int
	removed_count: int
	added_count: int
	block_type: str  # 'removed' | 'added' | 'modified'
	removed_lines: List[str]
	added_lines: List[str]


@dataclass
class RangeHistory:
	range: RemovedRange
	commits_oldest_to_newest: List[CommitInfo]


def parse_github_commit_url(url: str) -> Tuple[str, str, str]:
	"""Return (owner, repo, sha) for a GitHub commit URL."""
	parsed = urlparse(url)
	if parsed.netloc.lower() != "github.com":
		raise ValueError("Only GitHub commit URLs are supported (host must be github.com)")
	parts = [p for p in parsed.path.split('/') if p]
	if len(parts) < 4 or parts[2] != "commit":
		raise ValueError("Expected URL format: https://github.com/<owner>/<repo>/commit/<sha>")
	owner, repo, _, sha = parts[:4]
	if repo.endswith('.git'):
		repo = repo[:-4]
	return owner, repo, sha


def ensure_repo_cloned(owner: str, repo: str, cache_dir: Path) -> Repo:
	repo_dir = cache_dir / f"{owner}__{repo}"
	repo_url = f"https://github.com/{owner}/{repo}.git"
	cache_dir.mkdir(parents=True, exist_ok=True)
	if repo_dir.exists() and (repo_dir / ".git").exists():
		repository = Repo(str(repo_dir))
		repository.git.fetch("--all", "--tags", "--prune")
		return repository
	repository = Repo.clone_from(repo_url, str(repo_dir), multi_options=["--no-checkout"])  # type: ignore[arg-type]
	repository.git.fetch("--tags")
	return repository


def get_fix_commit_and_parent(repository: Repo, fix_sha: str) -> Tuple[str, str]:
	try:
		repository.git.fetch("origin", fix_sha)
	except git_exc.GitCommandError:
		pass
	try:
		fix_commit = repository.commit(fix_sha)
	except Exception as exc:
		raise GitCommandError(f"Commit not found: {fix_sha}") from exc
	if not fix_commit.parents:
		raise GitCommandError(f"Commit {fix_sha} has no parent; cannot analyze")
	parent_sha = fix_commit.parents[0].hexsha
	return fix_commit.hexsha, parent_sha


def parse_diff_blocks(diff_text: str) -> List[DiffBlock]:
	"""Parse unified diff into contiguous change blocks (removed/added/modified) and capture code lines."""
	blocks: List[DiffBlock] = []
	current_a_path: Optional[str] = None
	file_header_re = re.compile(r"^diff --git a/(.*?) b/(.*?)$")
	old_path_re = re.compile(r"^--- a/(.*?)$")
	hunk_re = re.compile(r"^@@ -(?P<a_start>\d+)(?:,(?P<a_count>\d+))? \+(?P<b_start>\d+)(?:,(?P<b_count>\d+))? @@")

	lines = diff_text.splitlines()
	i = 0
	while i < len(lines):
		line = lines[i]
		if file_header_re.match(line):
			current_a_path = None
			i += 1
			continue
		m_old = old_path_re.match(line)
		if m_old:
			current_a_path = m_old.group(1)
			i += 1
			continue
		m_hunk = hunk_re.match(line)
		if m_hunk and current_a_path:
			a_line = int(m_hunk.group("a_start"))
			b_line = int(m_hunk.group("b_start"))
			j = i + 1
			while j < len(lines) and not lines[j].startswith("diff --git ") and not lines[j].startswith("@@ "):
				content = lines[j]
				if content.startswith(' '):
					# Context: advance both sides
					a_line += 1
					b_line += 1
					j += 1
					continue
				# Start of a change block (one or more +/- lines until next context/hunk/file)
				block_a_start = a_line
				block_b_start = b_line
				removed_count = 0
				added_count = 0
				removed_lines: List[str] = []
				added_lines: List[str] = []
				while j < len(lines):
					ln = lines[j]
					if ln.startswith(' ' ) or ln.startswith('diff --git ') or ln.startswith('@@ '):
						break
					if ln.startswith('-') and not ln.startswith('--- '):
						removed_count += 1
						removed_lines.append(ln[1:])
						a_line += 1
					elif ln.startswith('+') and not ln.startswith('+++ '):
						added_count += 1
						added_lines.append(ln[1:])
						b_line += 1
					else:
						# Unknown marker; end block defensively
						break
					j += 1
				block_a_end = a_line - 1
				block_b_end = b_line - 1
				if removed_count > 0 and added_count > 0:
					btype = 'modified'
				elif removed_count > 0:
					btype = 'removed'
				else:
					btype = 'added'
				blocks.append(DiffBlock(
					file_path_in_parent=current_a_path,
					a_start=block_a_start,
					a_end=block_a_end,
					b_start=block_b_start,
					b_end=block_b_end,
					removed_count=removed_count,
					added_count=added_count,
					block_type=btype,
					removed_lines=removed_lines,
					added_lines=added_lines,
				))
				# Do not advance a_line/b_line here; already advanced within
				continue
			# End of hunk
			i = j
			continue
		i += 1
	return blocks


def collect_diff_blocks(repository: Repo, parent_sha: str, fix_sha: str) -> List[DiffBlock]:
	diff = repository.git.diff("-U3", "-M", "-C", parent_sha, fix_sha)
	return parse_diff_blocks(diff)


def get_commit_info(repository: Repo, sha: str) -> CommitInfo:
	c = repository.commit(sha)
	tag: Optional[str] = None
	try:
		desc = repository.git.describe("--tags", "--abbrev=0", c.hexsha).strip()
		if desc:
			tag = desc
	except git_exc.GitCommandError:
		pass
	return CommitInfo(
		sha=c.hexsha,
		author_name=c.author.name,
		author_email=c.author.email,
		author_date_iso=c.authored_datetime.isoformat(),
		tag=tag,
		subject=c.summary,
	)


def blame_range(repository: Repo, parent_sha: str, file_path: str, start: int, end: int) -> List[str]:
	args = [f"-L{start},{end}", "-w", "-M", "-C", "--porcelain", parent_sha, "--", file_path]
	out = repository.git.blame(*args)
	shas: List[str] = []
	for line in out.splitlines():
		if re.match(r"^[0-9a-f]{7,40} ", line):
			sha = line.split()[0]
			shas.append(sha)
	return shas


def trace_range_history(repository: Repo, parent_sha: str, file_path: str, start: int, end: int) -> List[CommitInfo]:
	format_str = "%H%x01%an%x01%ae%x01%aI%x01%s"
	args = ["-M", f"--format={format_str}", "--reverse", f"-L{start},{end}:{file_path}", parent_sha]
	try:
		out = repository.git.log(*args)
		commits: List[CommitInfo] = []
		for line in out.splitlines():
			parts = line.split("\x01")
			if len(parts) != 5:
				continue
			sha, an, ae, ai, subj = parts
			info = CommitInfo(sha=sha, author_name=an, author_email=ae, author_date_iso=ai, tag=None, subject=subj)
			commits.append(info)
		for i, c in enumerate(commits):
			if not c.tag:
				try:
					tag = repository.git.describe("--tags", "--abbrev=0", c.sha).strip()
				except git_exc.GitCommandError:
					tag = None
				commits[i] = dataclasses.replace(c, tag=tag)
		return commits
	except git_exc.GitCommandError:
		blame_shas = blame_range(repository, parent_sha, file_path, start, end)
		unique_ordered: List[str] = []
		for s in blame_shas:
			if s not in unique_ordered:
				unique_ordered.append(s)
		return [get_commit_info(repository, s) for s in unique_ordered]


def infer_added_block_origins(repository: Repo, parent_sha: str, file_path: str, insertion_line: int) -> List[CommitInfo]:
	"""Infer origins for an added-only block using nearby context history around the insertion point."""
	window_start = max(1, insertion_line - 2)
	window_end = max(window_start, insertion_line + 1)
	try:
		commits = trace_range_history(repository, parent_sha, file_path, window_start, window_end)
		return commits
	except Exception:
		shas = blame_range(repository, parent_sha, file_path, window_start, window_end)
		unique: List[str] = []
		for s in shas:
			if s not in unique:
				unique.append(s)
		return [get_commit_info(repository, s) for s in unique]


def group_blocks_by_file(blocks: List[DiffBlock]) -> Dict[str, List[DiffBlock]]:
	by_file: Dict[str, List[DiffBlock]] = defaultdict(list)
	for b in blocks:
		by_file[b.file_path_in_parent].append(b)
	for fp in by_file:
		by_file[fp].sort(key=lambda x: (x.a_start, x.a_end, x.b_start, x.b_end))
	return by_file


def _print_code_lines(prefix: str, lines: List[str]) -> None:
	for s in lines:
		print(f"{prefix}{s}")


def print_origins_tree(
	repository: Repo,
	owner: str,
	repo: str,
	fix_sha: str,
	parent_sha: str,
	blocks_by_file: Dict[str, List[DiffBlock]],
	verbose: bool,
) -> None:
	print(f"Repository: {owner}/{repo}")
	print(f"Fix commit: {fix_sha}")
	print(f"Analyzing change blocks against parent: {parent_sha}\n")
	for file_path, blocks in blocks_by_file.items():
		print(f"File: {file_path}")
		for b in blocks:
			if b.block_type == 'added':
				print(f"  Block [added] at -L {b.a_start} (inserts +L {b.b_start}..{b.b_end})")
				if verbose and b.added_lines:
					print("    Code added:")
					_print_code_lines("      + ", b.added_lines)
				origins = infer_added_block_origins(repository, parent_sha, file_path, b.a_start)
				if not origins:
					print("    (no adjacent context history found)")
				else:
					print("    Context owners near insertion:")
					for c in origins:
						sha_short = c.sha[:12]
						tag_part = f" [tag {c.tag}]" if c.tag else ""
						print(f"      {c.author_name} on {c.author_date_iso}: {sha_short}{tag_part}")
			elif b.block_type == 'removed':
				print(f"  Block [removed] -L {b.a_start}..{b.a_end}")
				if verbose and b.removed_lines:
					print("    Code removed:")
					_print_code_lines("      - ", b.removed_lines)
				origins = trace_range_history(repository, parent_sha, file_path, b.a_start, b.a_end)
				if not origins:
					print("    (no history found for removed lines)")
				else:
					for idx, c in enumerate(origins):
						if idx == 0:
							role = "introduced"
						elif idx == len(origins) - 1:
							role = "last touched"
						else:
							role = "modified"
						sha_short = c.sha[:12]
						tag_part = f" [tag {c.tag}]" if c.tag else ""
						print(f"    [{role}] by {c.author_name} on {c.author_date_iso}: {sha_short}{tag_part}")
						if c.subject:
							print(f"       subject: {c.subject}")
			elif b.block_type == 'modified':
				print(f"  Block [modified] -L {b.a_start}..{b.a_end} -> +L {b.b_start}..{b.b_end}")
				if verbose:
					if b.removed_lines:
						print("    Code removed:")
						_print_code_lines("      - ", b.removed_lines)
					if b.added_lines:
						print("    Code added:")
						_print_code_lines("      + ", b.added_lines)
				# Show origins of removed portion
				if b.a_end >= b.a_start:
					origins = trace_range_history(repository, parent_sha, file_path, b.a_start, b.a_end)
					if origins:
						for idx, c in enumerate(origins):
							if idx == 0:
								role = "introduced"
							elif idx == len(origins) - 1:
								role = "last touched"
							else:
								role = "modified"
							sha_short = c.sha[:12]
							tag_part = f" [tag {c.tag}]" if c.tag else ""
							print(f"    [{role}] by {c.author_name} on {c.author_date_iso}: {sha_short}{tag_part}")
							if c.subject:
								print(f"       subject: {c.subject}")
				# Also infer context owners where new code was inserted
				origins_added = infer_added_block_origins(repository, parent_sha, file_path, b.a_start)
				if origins_added:
					print("    Context owners near new code:")
					for c in origins_added:
						sha_short = c.sha[:12]
						tag_part = f" [tag {c.tag}]" if c.tag else ""
						print(f"      {c.author_name} on {c.author_date_iso}: {sha_short}{tag_part}")
		print()


def analyze_commit(url: str, workdir: Optional[Sequence[str]] = None, verbose: bool = False) -> None:
	owner, repo, fix_sha = parse_github_commit_url(url)
	cache_dir = Path(workdir) if workdir else Path.cwd() / ".faulty_commit_cache"
	repository = ensure_repo_cloned(owner, repo, cache_dir)
	fix_sha, parent_sha = get_fix_commit_and_parent(repository, fix_sha)
	blocks = collect_diff_blocks(repository, parent_sha, fix_sha)
	if not blocks:
		print("No change blocks detected in fix commit; nothing to analyze.")
		return
	blocks_by_file = group_blocks_by_file(blocks)
	print_origins_tree(repository, owner, repo, fix_sha, parent_sha, blocks_by_file, verbose)


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(description="Trace the origin of faulty code blocks fixed by a given GitHub commit.")
	parser.add_argument("commit_url", help="GitHub commit URL, e.g., https://github.com/owner/repo/commit/abcdef")
	parser.add_argument("--workdir", help="Directory to cache cloned repositories", default=None)
	parser.add_argument("--verbose", action="store_true", help="Show code blocks and detailed commit roles")
	args = parser.parse_args(argv)
	try:
		analyze_commit(args.commit_url, workdir=args.workdir, verbose=args.verbose)
		return 0
	except (ValueError, GitCommandError, git_exc.GitCommandError) as exc:
		print(f"Error: {exc}", file=sys.stderr)
		return 1


if __name__ == "__main__":
	sys.exit(main())
