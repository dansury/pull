<?php
declare(strict_types=1);
define('PULL_LIBRARY_ONLY', true);
require $argv[1];

function check($condition, string $message): void {
    if (!$condition) throw new RuntimeException($message);
}
function reject(callable $run): void {
    try { $run(); } catch (RuntimeException $error) { return; }
    throw new RuntimeException('Unexpected success');
}
function fixture_sha(string $content): string {
    return sha1('blob ' . strlen($content) . "\0" . $content);
}
function fixture_blob(string $content): array {
    return ['encoding' => 'base64', 'content' => base64_encode($content)];
}
$root = sys_get_temp_dir() . '/pull-incremental-' . bin2hex(random_bytes(6));
mkdir($root, 0700);
try {
    $sole = fixture_sha('same');
    $old = fixture_sha('old');
    $new = fixture_sha('new');
    $rows = [
        ['path'=>'site', 'type'=>'tree', 'mode'=>'040000'],
        ['path'=>'site/same.txt', 'type'=>'blob', 'mode'=>'100644', 'sha'=>$sole],
        ['path'=>'site/new.txt', 'type'=>'blob', 'mode'=>'100644', 'sha'=>$new],
        ['path'=>'site/.env', 'type'=>'blob', 'mode'=>'100644', 'sha'=>$new],
        ['path'=>'other/also-new.txt', 'type'=>'blob', 'mode'=>'100644', 'sha'=>$new],
    ];
    $keep = ALWAYS_KEEP;
    check(incremental_index($rows, 'site', $keep) === ['new.txt'=>$new, 'same.txt'=>$sole], 'exact subdirectory and keep files');
    reject(static function () use ($rows,$keep) { incremental_index($rows, 'missing', $keep); });
    reject(static function () use ($rows,$keep) { incremental_index(array_merge($rows, [
        ['path'=>'site/link', 'type'=>'blob', 'mode'=>'120000', 'sha'=>str_repeat('d',40)],
    ]), 'site', $keep); });
    check(!incremental_path('../secret') && !incremental_path('a\\b'), 'path escape rejected');
    check(tracking_interval('15') === 15 && tracking_interval('600') === 600
        && tracking_interval('14') === null && tracking_interval('86401') === null && tracking_interval('20x') === null, 'editable bounds');

    file_put_contents($root . '/same.txt', 'same');
    file_put_contents($root . '/old.txt', 'old');
    file_put_contents($root . '/edited.txt', 'operator edit');
    file_put_contents($root . '/untracked.txt', 'not in git');
    file_put_contents($root . '/.env', 'private');
    $next = incremental_index($rows, 'site', $keep);
    $prior = ['same.txt'=>$sole,'old.txt'=>$old,'edited.txt'=>$old];
    $calls = [];
    $fetch = static function (string $sha) use (&$calls, $new): array {
        $calls[] = $sha;
        if ($sha !== $new) throw new RuntimeException('Unexpected download');
        return fixture_blob('new');
    };
    $report = incremental_apply($root, $next, $prior, [], $keep, false, $fetch);
    check($calls === [$new] && $report['copied'] === 1 && $report['deleted'] === null, 'download only changed bytes');
    check(is_file($root . '/old.txt'), 'deletion defaults to off');
    $report = incremental_apply($root, $next, $next, $report['pending'], $keep, true, $fetch);
    check($calls === [$new] && $report['deleted'] === 1 && $report['blocked'] === 1, 'manual removal uses remembered deletions without fetch');
    check(!is_file($root . '/old.txt') && file_get_contents($root . '/edited.txt') === 'operator edit'
        && is_file($root . '/untracked.txt') && file_get_contents($root . '/.env') === 'private', 'preserve untracked/local/config');
    reject(static function () use ($root,$new,$old,$keep): void {
        incremental_apply($root, ['first.txt'=>$new, 'next.txt'=>$old], [], [], $keep, true,
            static function (string $sha) use ($new): array { return fixture_blob($sha === $new ? 'new' : 'wrong'); });
    });
    check(!file_exists($root . '/first.txt') && !file_exists($root . '/next.txt'), 'verify every download before applying');
    if (function_exists('symlink') && @symlink($root . '/untracked.txt', $root . '/link.txt')) {
        reject(static function () use ($root,$new,$keep,$fetch): void {
            incremental_apply($root, ['link.txt'=>$new], [], [], $keep, false, $fetch);
        });
    }
    if (function_exists('incremental_github_index')) {
        $head = str_repeat('a',40);
        $config = ['repo'=>'org/shop', 'subdir'=>'site'];
        $tree = str_repeat('b',40);
        $scope = 'fixture-scope';
        $keepHash = 'fixture-keep';
        $state = ['sha'=>$head,'scope'=>$scope,'keep_fingerprint'=>$keepHash,'managed'=>$next];
        check(incremental_current($state, ['sha'=>$head], $scope, $keepHash), 'unchanged exact commit avoids all file work');
        check(!incremental_current($state, ['sha'=>$head], $scope, 'changed'), 'changed keep rules invalidate fast path');
        check(incremental_kept('.agents/skills/example.md', $keep) && incremental_kept('.github/workflows/check.yml', $keep), 'keep local source tooling');
        file_put_contents($root . '/same.txt', 'local edit after previous deploy');
        $unchanged = incremental_apply($root, $next, $next, [], $keep, false, $fetch, true);
        check($unchanged['downloaded'] === 0 && file_get_contents($root . '/same.txt') === 'local edit after previous deploy', 'unchanged upstream blob does not replace locally edited file');
        $index = incremental_github_index($config,$head,'',$keep,
            static function (string $url) use ($head,$tree,$rows): array {
                if ($url === '/repos/org/shop/git/commits/' . $head) return [['sha'=>$head, 'tree'=>['sha'=>$tree]], ''];
                check($url === '/repos/org/shop/git/trees/' . $tree . '?recursive=1', 'read immutable tree SHA rather than commit SHA');
                return [['tree'=>$rows, 'sha'=>$tree, 'truncated'=>false], ''];
            });
        check($index === $next, 'provider index');
        check(incremental_github_index($config,$head,'',$keep,
            static function (string $url) use ($tree,$rows): array {
                check($url === '/repos/org/shop/git/trees/' . $tree . '?recursive=1', 'known tree skips commit request');
                return [['tree'=>$rows,'sha'=>$tree,'truncated'=>false],''];
            }, $tree) === $next, 'provider index from branch metadata');
        reject(static function () use ($config,$head,$keep): void {
            incremental_github_index($config,$head,'',$keep,static function (): array {
                return [['tree'=>[], 'truncated'=>true], ''];
            });
        });
    }
} finally { cleanup($root); }
echo 'Incremental file fetch, protected deletion, and tracking validation passed' . PHP_EOL;
