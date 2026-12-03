<?php
// Run each standalone file in a separate PHP process.
declare(strict_types=1);
define('PULL_LIBRARY_ONLY', true);
require $argv[1];

function check($condition, string $message): void {
    if (!$condition) throw new RuntimeException($message);
}
$gitlab = strpos($argv[1], 'gitlab') !== false;
$tokenName = $gitlab ? 'gl_token' : 'gh_token';
ob_start();
setup_field($tokenName, 'API token', '', 'token', true, []);
$html = ob_get_clean();
check(strpos($html, 'type="text"') !== false, 'token must not be a password input');
check(strpos($html, 'autocomplete="off"') !== false, 'token autocomplete');
check(strpos($html, 'new-password') === false, 'token must not advertise a new password');
check(strpos($html, '-webkit-text-security:disc') !== false, 'mask token in Chrome');
ob_start();
setup_field('password', 'Deploy password', '', '', true, []);
$html = ob_get_clean();
check(strpos($html, 'type="password"') !== false, 'keep actual password input');
check(strpos($html, 'autocomplete="new-password"') !== false, 'keep actual password autocomplete');

if ($gitlab) {
    class MockHttps {
        public $context;
        public static $body = '';
        public static $url = '';
        public static $headers = '';
        private $position = 0;
        public function stream_open($path, $mode, $options, &$opened_path) {
            self::$url = $path;
            self::$headers = stream_context_get_options($this->context)['http']['header'];
            return true;
        }
        public function stream_read($count) {
            $part = substr(self::$body, $this->position, $count);
            $this->position += strlen($part);
            return $part;
        }
        public function stream_eof() { return $this->position >= strlen(self::$body); }
        public function stream_stat() { return []; }
    }
    check(!function_exists('curl_init'), 'run this regression with php -n (mock stream transport)');
    if (in_array('https', stream_get_wrappers(), true)) stream_wrapper_unregister('https');
    stream_wrapper_register('https', MockHttps::class);
    $config = ['repo' => 'team/subgroup/project', 'branch' => 'feature/test', 'source' => 'branch', 'mr_number' => 0];
    MockHttps::$body = json_encode(['id' => str_repeat('a', 40), 'message' => "subject\nbody", 'author_name' => 'Author']);
    $track = resolve_target($config, 'test-token');
    check($track['sha'] === str_repeat('a', 40), 'branch SHA');
    check(strpos(MockHttps::$url, '/api/v4/projects/team%2Fsubgroup%2Fproject/repository/commits/feature%2Ftest') !== false, 'nested project and branch encoding: ' . MockHttps::$url);
    check(strpos(MockHttps::$headers, 'PRIVATE-TOKEN: test-token') !== false, 'GitLab token header');
    $config['source'] = 'pr';
    $config['mr_number'] = 42;
    MockHttps::$body = json_encode(['sha' => str_repeat('b', 40), 'source_project_id' => 123, 'title' => 'Preview',
        'source_branch' => 'feature/test', 'target_branch' => 'main', 'author' => ['username' => 'dev'], 'state' => 'opened']);
    $track = resolve_target($config, 'test-token');
    check(strpos(MockHttps::$url, '/merge_requests/42') !== false, 'MR API path');
    check($track['sha'] === str_repeat('b', 40) && !$track['fatal'], 'MR SHA');
    check($track['pr']['source_project_id'] === 123, 'fork archive project');
    MockHttps::$body = '{}';
    check(resolve_target($config, '')['fatal'], 'missing MR SHA must abort');
    check(strpos(pat_url('', false), '/-/user_settings/personal_access_tokens?') !== false, 'GitLab token URL');
    check(strpos(pat_url('', false), 'scopes=read_api') !== false, 'GitLab token scope');
    $file = tempnam(sys_get_temp_dir(), 'pull-test-');
    try {
        $_POST = ['repo' => 'team/subgroup/project', 'branch' => 'feature/test', 'gl_token' => 'test-token'];
        ob_start();
        handle_setup_post($file);
        ob_end_clean();
        $saved = load_config($file);
        check($saved['repo'] === 'team/subgroup/project', 'nested project setup validation');
        check($saved['gl_token'] === 'test-token', 'GitLab config token');
    } finally { @unlink($file); }
}
echo ($gitlab ? 'GitLab' : 'GitHub') . " PHP regression passed\n";
