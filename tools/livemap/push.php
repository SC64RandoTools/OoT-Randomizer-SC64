<?php
// Receives the SC64 bridge's memory snapshot for the live map and stores it as data/state.json.
// The bridge authenticates with the key from config.php (header X-Livemap-Key).

header('Content-Type: application/json');

$config = require __DIR__ . '/config.php';
$expected = is_array($config) ? ($config['key'] ?? '') : '';

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    http_response_code(405);
    exit('{"error":"POST only"}');
}
$key = $_SERVER['HTTP_X_LIVEMAP_KEY'] ?? '';
if (!is_string($expected) || strlen($expected) < 16 || !is_string($key) || !hash_equals($expected, $key)) {
    http_response_code(403);
    exit('{"error":"bad key"}');
}

$max = 1 << 20;
$body = file_get_contents('php://input', false, null, 0, $max + 1);
if ($body === false || strlen($body) > $max) {
    http_response_code(413);
    exit('{"error":"too large"}');
}
$in = json_decode($body, true);
if (!is_array($in) || !isset($in['regions']) || !is_array($in['regions']) || count($in['regions']) > 16) {
    http_response_code(400);
    exit('{"error":"bad request"}');
}

$regions = [];
foreach ($in['regions'] as $r) {
    if (!is_array($r) || count($r) !== 2 || !is_int($r[0]) || $r[0] < 0 || $r[0] > 0x7FFFFFFF
            || !is_string($r[1]) || strlen($r[1]) % 2 !== 0 || strlen($r[1]) > 0x20000
            || ($r[1] !== '' && !ctype_xdigit($r[1]))) {
        http_response_code(400);
        exit('{"error":"bad region"}');
    }
    $regions[] = [$r[0], strtolower($r[1])];
}

$out = json_encode([
    'stamp' => bin2hex(random_bytes(8)),
    'time' => time(),
    'regions' => $regions,
]);

$dir = __DIR__ . '/data';
$tmp = tempnam($dir, 'state');
if ($tmp === false || file_put_contents($tmp, $out) === false) {
    http_response_code(500);
    exit('{"error":"cannot write"}');
}
chmod($tmp, 0644);
if (!rename($tmp, $dir . '/state.json')) {
    @unlink($tmp);
    http_response_code(500);
    exit('{"error":"cannot write"}');
}
echo '{"ok":true}';
