<?php
declare(strict_types=1);

namespace Atlant\Deploy;

use Bitrix\Main\Config\Option;

// Identical vendored copy in Bitrix modules; the canonical source is dansury/pull.
if (!class_exists(UpdateControl::class, false)) {
final class TokenFailure extends \RuntimeException {}
final class UpdateControl
{
    private const REJECTED = 'github_update_rejected_hash';

    public static function effective(string $saved): string
    {
        return $saved !== '' ? $saved : (string)(getenv('GITHUB_TOKEN') ?: '');
    }

    public static function tokenUrl(string $repo): string
    {
        $parts = explode('/', $repo, 2);
        return 'https://github.com/settings/personal-access-tokens/new?' . http_build_query([
            'name' => substr('Deploy ' . ($parts[1] ?? $repo), 0, 40),
            'description' => 'Read-only deploy for ' . $repo,
            'target_name' => $parts[0], 'expires_in' => 'none', 'contents' => 'read',
        ], '', '&', PHP_QUERY_RFC3986);
    }

    public static function classify(int $status, string $remaining, string $body): string
    {
        if ($status === 200) {
            $data = json_decode($body, true);
            return is_string($data['sha'] ?? null) && preg_match('/\A[0-9a-f]{40}\z/D', $data['sha']) ? 'ok' : 'unavailable';
        }
        if ($status === 401 || $status === 404) return 'invalid';
        if ($status === 403 && $remaining !== '0') {
            $message = strtolower((string)(json_decode($body, true)['message'] ?? ''));
            if (strpos($message, 'resource not accessible') !== false ||
                strpos($message, 'bad credentials') !== false ||
                strpos($message, 'requires authentication') !== false) return 'invalid';
        }
        return 'unavailable';
    }

    /** Only call from an explicit administrator POST (never on page render). */
    public static function check(string $repo, string $branch, string $token): string
    {
        if (!preg_match('~\A[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\z~D', $repo) ||
            !preg_match('/\A[A-Za-z0-9_]{10,256}\z/D', $token)) return 'invalid';
        if (!function_exists('curl_init')) return 'unavailable';
        $curl = curl_init('https://api.github.com/repos/' . $repo . '/commits/' . rawurlencode($branch));
        if (!$curl) return 'unavailable';
        $body = ''; $remaining = '';
        try {
            if (!curl_setopt_array($curl, [
                CURLOPT_PROTOCOLS => CURLPROTO_HTTPS, CURLOPT_FOLLOWLOCATION => false,
                CURLOPT_CONNECTTIMEOUT => 8, CURLOPT_TIMEOUT => 15,
                CURLOPT_USERAGENT => 'Atlant-Pull-Update',
                CURLOPT_HTTPHEADER => ['Authorization: Bearer ' . $token, 'Accept: application/vnd.github+json'],
                CURLOPT_HEADERFUNCTION => static function ($handle, string $line) use (&$remaining): int {
                    if (stripos($line, 'X-RateLimit-Remaining:') === 0) $remaining = trim(substr($line, 22));
                    return strlen($line);
                },
                CURLOPT_WRITEFUNCTION => static function ($handle, string $chunk) use (&$body): int {
                    if (strlen($body) + strlen($chunk) > 1024 * 1024) return 0;
                    $body .= $chunk; return strlen($chunk);
                },
            ]) || curl_exec($curl) === false) return 'unavailable';
            return self::classify((int)curl_getinfo($curl, CURLINFO_RESPONSE_CODE), $remaining, $body);
        } finally {curl_close($curl);}
    }

    public static function ready(string $module, string $token): bool
    {
        if (!preg_match('/\A[A-Za-z0-9_]{10,256}\z/D', $token)) return false;
        $stored = Option::get($module, self::REJECTED, '');
        return $stored === '' || !hash_equals($stored, hash('sha256', $token));
    }

    public static function record(string $module, string $token, string $status): void
    {
        if ($status === 'invalid' && $token !== '') Option::set($module, self::REJECTED, hash('sha256', $token));
        elseif ($status === 'ok') Option::set($module, self::REJECTED, '');
    }

    public static function verify(string $module, string $repo, string $branch, string $token): void
    {
        $status = self::check($repo, $branch, $token);
        self::record($module, $token, $status);
        if ($status === 'invalid') throw new TokenFailure('GitHub отклонил токен или не предоставил доступ к репозиторию. Получите новый токен.');
        if ($status !== 'ok') throw new TokenFailure('GitHub временно недоступен. Токен не сброшен; повторите позже.');
    }

    public static function validateNew(string $repo, string $branch, string $token): void
    {
        $status = self::check($repo,$branch,$token);
        if ($status === 'invalid') throw new TokenFailure('Токен не даёт доступ к репозиторию. Создайте токен с Contents: Read.');
        if ($status !== 'ok') throw new TokenFailure('GitHub временно недоступен. Токен не сохранён.');
    }

    public static function flash(string $module, bool $ok, string $text): void
    {
        $_SESSION['atlant_deploy_' . $module] = [$ok, $text];
    }

    /** Single primary action; credentials are never written to HTML, URLs, or logs. */
    public static function render(string $module, string $repo, string $token, string $url, string $field = 'atlant_deploy_action', string $update = 'quick_update', string $save = 'quick_token'): void
    {
        global $USER;
        if (!$USER || !$USER->IsAdmin()) return;
        $e = static function ($value): string {return htmlspecialchars((string)$value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');};
        $message = $_SESSION['atlant_deploy_' . $module] ?? null;
        unset($_SESSION['atlant_deploy_' . $module]);
        ?>
        <section id="atlant-module-update" style="margin-top:24px">
            <?php if (is_array($message)): ?><p role="<?= $message[0] ? 'status' : 'alert' ?>"><?= $e($message[1]) ?></p><?php endif; ?>
            <?php if (self::ready($module, $token)): ?>
                <form method="post" action="<?= $e($url) ?>">
                    <?= bitrix_sessid_post() ?>
                    <input type="hidden" name="<?= $e($field) ?>" value="<?= $e($update) ?>">
                    <button class="adm-btn" type="submit">Обновить модуль</button>
                </form>
            <?php else: ?>
                <p><a class="adm-btn" href="<?= $e(self::tokenUrl($repo)) ?>" target="_blank" rel="noopener noreferrer">Получить GitHub-токен</a></p>
                <p>На GitHub выберите Only select repositories → <b><?= $e($repo) ?></b>, создайте токен с Contents: Read (без срока действия, если GitHub разрешает) и вставьте его сюда.</p>
                <form method="post" action="<?= $e($url) ?>">
                    <?= bitrix_sessid_post() ?>
                    <input type="hidden" name="<?= $e($field) ?>" value="<?= $e($save) ?>">
                    <label>GitHub-токен <input type="password" name="github_update_token" autocomplete="new-password" size="40" required></label>
                    <button type="submit" class="adm-btn">Сохранить токен</button>
                </form>
            <?php endif; ?>
        </section>
        <?php
    }
}
}
