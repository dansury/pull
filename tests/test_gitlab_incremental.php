<?php
declare(strict_types=1);
define('PULL_LIBRARY_ONLY', true);
require __DIR__ . '/../gitlab/pull-gitlab.php';

$revision = str_repeat('a', 40);
$blob = sha1("blob 4\0test");
$pages = [
    [['path' => 'deploy', 'type' => 'tree', 'mode' => '040000']],
    [['path' => 'deploy/test.txt', 'type' => 'blob', 'mode' => '100644', 'id' => $blob]],
    [],
];
$calls = [];
$api = static function (string $url, string $token) use ($revision, &$calls, $pages): array {
    $calls[] = $url;
    $page = count($calls);
    if ($url !== '/projects/123/repository/tree?ref=' . $revision . '&recursive=true&per_page=100&page=' . $page
        || $token !== 'fixture-token' || !isset($pages[$page - 1])) throw new RuntimeException('Unexpected provider request');
    return [$pages[$page - 1], ''];
};
$index = incremental_gitlab_index('123', 'deploy', $revision, 'fixture-token', ALWAYS_KEEP, $api);
if (count($calls) !== 3 || $index !== ['test.txt' => $blob]) throw new RuntimeException('Missing later entries');
foreach ([[null, 'unavailable'], [['message' => 'not a list'], ''], [$pages[0], '']] as $bad) {
    $calls = [];
    $badApi = static function (string $path) use (&$calls, $pages, $bad): array {
        $calls[] = $path;
        return count($calls) === 1 ? [$pages[0], ''] : $bad;
    };
    $rejected = false;
    try { incremental_gitlab_index('team/project', 'deploy', $revision, '', ALWAYS_KEEP, $badApi); }
    catch (RuntimeException $error) { $rejected = true; }
    if (!$rejected || count($calls) !== 2) throw new RuntimeException('Partial or duplicate tree must stop the deployment');
}
$state = ['sha'=>$revision, 'scope'=>'fixture', 'project'=>'123', 'keep_hash'=>'policy'];
if (!incremental_current($state, ['sha'=>$revision], 'fixture', '123', 'policy')
    || incremental_current($state, ['sha'=>$revision], 'fixture', '999', 'policy')
    || incremental_current($state, ['sha'=>$revision], 'fixture', '123', 'different')) {
    throw new RuntimeException('Same-head shortcut ignored project or protected-path configuration.');
}
$root = sys_get_temp_dir() . '/pull-gitlab-delta-' . bin2hex(random_bytes(6));
mkdir($root, 0700);
try {
    file_put_contents($root . '/unchanged.txt', 'local edit');
    $content = 'one changed path';
    $changed = sha1('blob ' . strlen($content) . "\0" . $content);
    $prior = ['unchanged.txt' => $blob, 'removed.txt' => $blob];
    $result = incremental_apply($root, ['unchanged.txt'=>$blob, 'changed.txt'=>$changed], $prior, [], ALWAYS_KEEP, false,
        static function (string $sha) use ($changed, $content): array {
            if ($sha !== $changed) throw new RuntimeException('Fetched an unchanged upstream file.');
            return ['encoding'=>'base64', 'content'=>base64_encode($content)];
        }, true);
    if ($result['downloaded'] !== 1 || $result['copied'] !== 1 || $result['deleted'] !== null
        || file_get_contents($root . '/unchanged.txt') !== 'local edit') {
        throw new RuntimeException('A known GitLab change touched files outside the delta.');
    }
} finally {
    foreach (glob($root . '/*') as $path) unlink($path);
    rmdir($root);
}
echo "GitLab immutable fork, pagination, and protected delta fixtures passed\n";
