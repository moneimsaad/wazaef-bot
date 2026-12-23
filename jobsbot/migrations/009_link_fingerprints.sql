-- The channel now writes "🔗 https://..." without "لينك الإعلان:", so these ads were compared by text.
-- Same value as textnorm.fingerprint gives for an ad with a link.
UPDATE jobs SET fingerprint = encode(sha256(convert_to(
    rtrim(substring(body FROM '🔗[[:space:]]*(https?://[^[:space:]]+)'), '/'), 'UTF8')), 'hex')
WHERE body ~ '🔗[[:space:]]*https?://';
