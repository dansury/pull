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
echo "GitLab immutable fork and complete pagination fixtures passed\n";
