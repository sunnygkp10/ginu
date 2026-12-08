#!/bin/sh
# brand_leaks.sh — list every place the old product name "vori" still shows.
#
#   sh scripts/brand_leaks.sh [-q] [--comments] <path>...
#
# Paths are relative to the repo root (or absolute inside it), files or
# directories. Prints `path:line: text` for each leaking line, then a count per
# top-level directory on stderr. Exits 1 if anything leaked, 0 if clean, 2 on a
# usage error. -q prints only the counts. Comments in code files are not
# shown to anyone and are ignored; --comments counts them too.
# A leak is the word `vori` in any case, where `_` counts as part of a word
# (so VORI_MODEL and __voriNative never match), that is not one of the names
# the rename keeps. Those are listed in scripts/brand-allowlist.txt (override
# with BRAND_ALLOWLIST=<file>); read its header before adding to it. Names
# sheet.
#
# Plain sh + perl, no project dependencies, so any lane can run it.

set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
ALLOWLIST=${BRAND_ALLOWLIST:-"$ROOT/scripts/brand-allowlist.txt"}

exec perl -e '
use strict;
use warnings;
use File::Find ();

my ($root, $allowlist, @args) = @ARGV;
my ($quiet, $with_comments) = (0, 0);
@args = grep {
      $_ eq "-q"         ? do { $quiet = 1; 0 }
    : $_ eq "--comments" ? do { $with_comments = 1; 0 }
    : 1
} @args;
if (!@args) {
    print STDERR "usage: sh scripts/brand_leaks.sh [-q] [--comments] <path>...\n";
    exit 2;
}
my $slash_ext = qr/\.(?:[cm]?[jt]sx?|rs|swift|kts?|java|css|scss|astro|go|[ch]|mm?)$/i;
my $hash_ext = qr/(?:\.(?:py|pyi|sh|toml|ya?ml|rb|cfg|ini|conf)|\/(?:Makefile|Dockerfile))$/i;

sub glob_re {
    my ($g) = @_;
    my $re = "";
    while (length $g) {
        if    ($g =~ s{^\*\*/}{}) { $re .= "(?:.*/)?" }
        elsif ($g =~ s{^\*\*}{})  { $re .= ".*" }
        elsif ($g =~ s{^\*}{})    { $re .= "[^/]*" }
        elsif ($g =~ s{^\?}{})    { $re .= "[^/]" }
        else  { $g =~ s{^(.)}{}s; $re .= quotemeta $1 }
    }
    return qr/^$re$/;
}

# --- the allowlist ---------------------------------------------------------
my (@skip, @cuts);    # cut: [regex, path-regex or undef, 1 = only in / 0 = except]
open my $al, "<", $allowlist or do { print STDERR "brand_leaks: cannot read $allowlist: $!\n"; exit 2 };
while (my $l = <$al>) {
    chomp $l;
    next if $l =~ /^\s*(?:#|$)/;
    my ($kind, $rest) = $l =~ /^(\w+)\s+(.*?)\s*$/ or do { print STDERR "brand_leaks: bad allowlist line: $l\n"; exit 2 };
    my $ok = eval {
        if    ($kind eq "skip")  { push @skip, glob_re($rest) }
        elsif ($kind eq "token") { push @cuts, [qr/$rest/i, undef, 1] }
        elsif ($kind eq "in" || $kind eq "except") {
            my ($g, $re) = $rest =~ /^(\S+)\s+(.*)$/ or die "needs a glob and a regex\n";
            push @cuts, [qr/$re/i, glob_re($g), $kind eq "in" ? 1 : 0];
        }
        else { die "unknown kind \"$kind\"\n" }
        1;
    };
    if (!$ok) { print STDERR "brand_leaks: bad allowlist line: $l\n  $@"; exit 2 }
}
close $al;

# The package directory keeps its name, so its real subdirectories are paths,
# not leaks: vori/state/, vori/platform/linux. Read from disk so a new
# subpackage needs no allowlist edit.
if (opendir my $dh, "$root/vori") {
    my @sub = sort grep { !/^[._]/ && -d "$root/vori/$_" } readdir $dh;
    closedir $dh;
    push @cuts, [qr/\bvori\/(?:@{[join "|", map quotemeta, @sub]})(?![\w-])/i, undef, 1] if @sub;
}

my $word = qr/(?<![A-Za-z0-9_])vori(?![A-Za-z0-9_])/i;
my $binary_ext = qr/\.(?:png|jpe?g|gif|ico|icns|webp|avif|pdf|zip|gz|tgz|dmg|exe|dll|so|dylib|wasm|woff2?|ttf|otf|mp3|wav|m4a|ogg|mp4|mov|onnx|bin|pt|safetensors|pyc|sqlite|db)$/i;

sub skipped { my ($p) = @_; for (@skip) { return 1 if $p =~ $_ } 0 }

# --- scan ------------------------------------------------------------------
my (%per_dir, $total, $files);
my %seen;

sub scan_file {
    my ($rel) = @_;
    return if $seen{$rel}++;
    return if skipped($rel) || $rel =~ $binary_ext;
    my $abs = "$root/$rel";
    return if -s $abs > 5_000_000 || !-T $abs;
    my @mine = map { $_->[0] } grep { !defined $_->[1] || (($rel =~ $_->[1]) ? $_->[2] : !$_->[2]) } @cuts;
    my $style = $with_comments ? "" : $rel =~ $slash_ext ? "slash" : $rel =~ $hash_ext ? "hash" : "";
    open my $fh, "<", $abs or return;
    my $hit = 0;
    my $in_block = 0;
    my ($doc, $prev, $is_py) = ("", "", scalar($rel =~ /\.pyi?$/));
    while (my $line = <$fh>) {
        my $t = $line;
        if ($style eq "slash") {
            # Comments are not shown to anyone. Block comments are tracked
            # across lines, but only open where code could start one, so a
            # glob like src/**/*.ts inside a string does not; a // after a
            # colon is a URL, not a comment.
            if ($in_block) {
                if ($t =~ s{^.*?\*/}{}s) { $in_block = 0 } else { next }
            }
            $t =~ s{(?:^|(?<=[\s;{}(),]))/\*.*?\*/}{}gs;
            if ($t =~ s{(?:^|(?<=[\s;{}(),]))/\*.*$}{}s) { $in_block = 1 }
            $t =~ s{(?<![:\w"\x27`\\])//.*$}{}s;
        }
        elsif ($style eq "hash") {
            # Python docstrings are comments too: a triple-quoted string
            # opening a module or following a line that ends in a colon.
            # Any other triple-quoted string (a prompt, a message) is text.
            if ($doc ne "") {
                $doc = "" if $t =~ /\Q$doc\E/;
                next;
            }
            my ($q, $rest) = $is_py ? $t =~ /^\s*[rRuU]?("""|\x27\x27\x27)(.*)$/s : ();
            if (defined $q && ($prev eq "" || $prev =~ /:\s*$/)) {
                $doc = $q unless index($rest, $q) >= 0;
                $prev = "docstring";
                next;
            }
            $t =~ s{(?:^|(?<=\s))#.*$}{}s;
            $prev = $t if $t =~ /\S/;
        }
        next unless $t =~ $word;
        $t =~ s/$_//g for @mine;
        next unless $t =~ $word;
        $hit = 1;
        $total++;
        my ($top) = $rel =~ m{^([^/]+)/} ? ($1) : ("(root)");
        $per_dir{$top}++;
        if (!$quiet) {
            chomp $line;
            $line =~ s/^\s+//;
            if (length $line > 200) {
                # Bytes, not characters: drop a UTF-8 sequence the cut split.
                $line = substr($line, 0, 200);
                $line =~ s/[\xC0-\xFF][\x80-\xBF]*\z//;
                $line .= " …";
            }
            print "$rel:$.: $line\n";
        }
    }
    close $fh;
    $files++ if $hit;
}

for my $arg (@args) {
    my $rel = $arg;
    $rel =~ s{^\Q$root\E/?}{};
    $rel =~ s{^\./}{};
    $rel =~ s{/+$}{};
    my $abs = "$root/$rel";
    if (!-e $abs) { print STDERR "brand_leaks: no such path: $arg\n"; exit 2 }
    if (-f $abs) { scan_file($rel); next }
    File::Find::find({
        no_chdir => 1,
        preprocess => sub { sort @_ },
        wanted => sub {
            my $r = substr($File::Find::name, length($root) + 1);
            if (-d $_) {
                $File::Find::prune = 1 if $r ne $rel && skipped("$r/");
                return;
            }
            scan_file($r) if -f $_;
        },
    }, $abs);
}

$total ||= 0;
$files ||= 0;
printf STDERR "%-16s %6d\n", $_, $per_dir{$_} for sort keys %per_dir;
print STDERR "brand_leaks: $total leaking line(s) in $files file(s)\n";
exit($total ? 1 : 0);
' "$ROOT" "$ALLOWLIST" "$@"
