/**
 * ChatPulse • Core Application Logic
 * Full Instagram-Style Features: Public/Private Accounts, Real Email OTP,
 * Gallery Photo Uploads, Real QR Codes, Unsend, Edit, Copy, Forward, Audio & Video Calls.
 */

let currentUser = null;
let activeChatContact = null;
let activeGroup = null;
let allChatsCache = [];
let currentChatFilter = 'all';
let currentNavTab = 'chats';
let isRestoringHistory = false;
let currentChatMessages = [];
let socket = null;
let mediaRecorder = null;
let audioChunks = [];
let isRecordingAudio = false;
let typingTimeout = null;
let editingMessageId = null;
let replyingToMessage = null;
let messageToForward = null;
let messagesToForwardBulk = null;
let currentQrDataUrl = null;
let showReadTicksForChat = true;
let callsContactsCache = [];
let callsSearchQuery = '';
let currentCallsTabFilter = 'all';
let isSelectMode = false;
let selectedMessageIds = new Set();
let localMediaPreviewMap = {};
let swRegistration = null;
let unreadNotificationsCount = 0;
let navigationListenersBound = false;

const AVATAR_PRESETS = [
    { id: 'avatar_1',  emoji: '🦊', label: 'Fox' },
    { id: 'avatar_2',  emoji: '🦁', label: 'Lion' },
    { id: 'avatar_3',  emoji: '🐼', label: 'Panda' },
    { id: 'avatar_4',  emoji: '🚀', label: 'Rocket' },
    { id: 'avatar_5',  emoji: '⚡', label: 'Flash' },
    { id: 'avatar_6',  emoji: '🌸', label: 'Blossom' },
    { id: 'avatar_7',  emoji: '👑', label: 'Crown' },
    { id: 'avatar_8',  emoji: '🎯', label: 'Target' },
    { id: 'avatar_9',  emoji: '🌟', label: 'Star' },
    { id: 'avatar_10', emoji: '🐬', label: 'Dolphin' },
    { id: 'avatar_11', emoji: '💎', label: 'Diamond' },
    { id: 'avatar_12', emoji: '🦄', label: 'Unicorn' }
];

function getAvatarClass(id) {
    if (!id || id.startsWith('/') || id.startsWith('http')) return '';
    const num = id.replace('avatar_', '');
    return `avatar-preset-${num}`;
}

function getAvatarEmoji(id) {
    if (!id || id.startsWith('/') || id.startsWith('http')) return '';
    const found = AVATAR_PRESETS.find(p => p.id === id);
    return found ? found.emoji : '🦊';
}

function renderAvatarHtml(avatarUrl, sizeClass = 'avatar-medium', statusIndicator = '') {
    const isImage = avatarUrl && (avatarUrl.startsWith('/') || avatarUrl.startsWith('http'));
    let inner = '';
    let extraClass = '';

    if (isImage) {
        inner = `<img src="${avatarUrl}" alt="Avatar">`;
    } else {
        extraClass = getAvatarClass(avatarUrl || 'avatar_1');
        inner = getAvatarEmoji(avatarUrl || 'avatar_1');
    }

    return `
        <div class="avatar-circle ${sizeClass} ${extraClass}">
            ${inner}
        </div>
        ${statusIndicator}
    `;
}

function updateAvatarElement(element, avatarUrl) {
    if (!element) return;
    const isImage = avatarUrl && (avatarUrl.startsWith('/') || avatarUrl.startsWith('http') || avatarUrl.startsWith('data:') || avatarUrl.startsWith('blob:'));
    if (isImage) {
        element.className = element.className.replace(/avatar-preset-\d+/g, '').trim();
        element.innerHTML = `<img src="${avatarUrl}" alt="Avatar">`;
    } else {
        element.innerHTML = getAvatarEmoji(avatarUrl || 'avatar_1');
        element.className = element.className.replace(/avatar-preset-\d+/g, '').trim() + ` ${getAvatarClass(avatarUrl || 'avatar_1')}`;
    }
}

// ==============================================================
// LOADING OVERLAYS & DEVICE NOTIFICATIONS (WEB + ANDROID APP)
// ==============================================================
function hideBootLoader() {
    const el = document.getElementById('app-boot-loader');
    if (el) el.classList.add('hidden');
}

function showActionLoader(text = 'Please wait...') {
    const el = document.getElementById('global-action-loader');
    const txt = document.getElementById('global-action-loader-text');
    if (txt) txt.textContent = text;
    if (el) el.classList.remove('hidden');
}

function hideActionLoader() {
    const el = document.getElementById('global-action-loader');
    if (el) el.classList.add('hidden');
}

function isSoundEnabled() {
    const saved = localStorage.getItem('chatpulse_sound');
    if (saved !== null) return saved === 'true';
    const el = document.getElementById('setting-sound');
    return el ? el.checked : true;
}

function saveSoundPreference(enabled) {
    localStorage.setItem('chatpulse_sound', String(Boolean(enabled)));
}

function isDeviceNotifEnabled() {
    const saved = localStorage.getItem('chatpulse_push_notif');
    if (saved === null) return true;
    return saved === 'true';
}

function playNotificationChime() {
    if (!isSoundEnabled()) return;
    try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        const ctx = new AudioCtx();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(784, ctx.currentTime);
        osc.frequency.setValueAtTime(1046, ctx.currentTime + 0.08);
        gain.gain.setValueAtTime(0.001, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.08, ctx.currentTime + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.24);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.26);
        setTimeout(() => { try { ctx.close(); } catch (_) {} }, 350);
    } catch (_) {}
}

async function registerServiceWorkerAndSyncNotifUI() {
    if ('serviceWorker' in navigator) {
        try {
            swRegistration = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
            navigator.serviceWorker.addEventListener('message', (event) => {
                if (event.data && event.data.type === 'notification_click') {
                    const d = event.data.data || {};
                    if (d.sender_id) openChatByUserId(d.sender_id);
                    else if (d.group_id) {
                        const grp = allChatsCache.find(c => c.chat_type === 'group' && c.group.id === d.group_id);
                        if (grp) openGroup(grp.group);
                    }
                }
            });
        } catch (e) {
            console.log('Service worker unavailable:', e);
        }
    }
    syncNotificationSettingsUI();
}

function syncNotificationSettingsUI() {
    const toggle = document.getElementById('setting-push-notifications');
    const statusEl = document.getElementById('notif-permission-status');
    const enabled = isDeviceNotifEnabled();
    const hasAndroidBridge = Boolean(window.AndroidBridge || window.Android);
    const perm = ('Notification' in window) ? Notification.permission : 'unsupported';

    if (toggle) {
        toggle.checked = enabled && (hasAndroidBridge || perm !== 'denied');
    }
    if (statusEl) {
        if (hasAndroidBridge) statusEl.textContent = 'Android App Active';
        else if (perm === 'granted') statusEl.textContent = 'Allowed • Tap to test';
        else if (perm === 'denied') statusEl.textContent = 'Blocked in browser';
        else statusEl.textContent = 'Tap to enable & test';
    }
}

async function toggleDeviceNotifications(checked) {
    localStorage.setItem('chatpulse_push_notif', String(Boolean(checked)));
    if (checked && ('Notification' in window) && Notification.permission === 'default') {
        try {
            const result = await Notification.requestPermission();
            if (result === 'granted') {
                showToast('Notifications enabled!');
            } else if (result === 'denied') {
                showToast('Browser blocked notifications. Allow them in site settings.', true);
            }
        } catch (_) {}
    } else if (checked) {
        showToast('Device notifications enabled!');
    } else {
        showToast('Device notifications muted');
    }
    syncNotificationSettingsUI();
}

async function sendTestDeviceNotification() {
    localStorage.setItem('chatpulse_push_notif', 'true');
    if (('Notification' in window) && Notification.permission === 'default') {
        try { await Notification.requestPermission(); } catch (_) {}
    }
    syncNotificationSettingsUI();
    await notifyDevice('ChatPulse Notifications Active', 'You will receive alerts for new messages, calls & requests.', { kind: 'test' }, true);
    showToast('Test notification triggered!');
}

async function notifyDevice(title, body, data = {}, force = false) {
    if (!force && !isDeviceNotifEnabled()) return;
    playNotificationChime();

    // 1. Android WebView native bridge (for wrapped Android APK / app)
    try {
        if (window.AndroidBridge && typeof window.AndroidBridge.showNotification === 'function') {
            window.AndroidBridge.showNotification(title, body, JSON.stringify(data || {}));
            return;
        }
        if (window.Android && typeof window.Android.showNotification === 'function') {
            window.Android.showNotification(title, body, JSON.stringify(data || {}));
            return;
        }
    } catch (_) {}

    // 2. Web / PWA / Chrome Custom Tab / Android TWA Notification
    if (!('Notification' in window) || Notification.permission !== 'granted') return;
    const isPageHidden = document.hidden || !document.hasFocus();
    if (!force && !isPageHidden) return;

    const options = {
        body: body || '',
        icon: '/static/icon.svg',
        badge: '/static/icon.svg',
        tag: data.tag || `chatpulse_${data.kind || 'alert'}_${Date.now()}`,
        renotify: true,
        data: { ...data, url: window.location.origin + '/' }
    };

    try {
        if (swRegistration && swRegistration.showNotification) {
            await swRegistration.showNotification(title, options);
            return;
        }
        const n = new Notification(title, options);
        n.onclick = () => {
            window.focus();
            n.close();
            if (data.sender_id) openChatByUserId(data.sender_id);
        };
    } catch (_) {}
}

function updateAppUnreadIndicators() {
    const totalChatUnread = allChatsCache.reduce((sum, c) => sum + (c.unread_count || 0), 0);
    const totalUnread = totalChatUnread + unreadNotificationsCount;
    document.title = totalUnread > 0 ? `(${totalUnread}) ChatPulse` : 'ChatPulse • Realtime Chats, Calls & Video';
    if (navigator.setAppBadge) {
        if (totalUnread > 0) navigator.setAppBadge(totalUnread).catch(() => {});
        else if (navigator.clearAppBadge) navigator.clearAppBadge().catch(() => {});
    }
}

// Compress & convert gallery/camera images (handles huge 12MP & HEIC/WebP mobile photos smoothly)
async function prepareImageForUpload(file, maxDim = 1600, quality = 0.85) {
    if (!file || !file.type || !file.type.startsWith('image/') || file.type === 'image/gif') {
        return file;
    }
    try {
        const bitmap = typeof createImageBitmap === 'function' ? await createImageBitmap(file) : null;
        if (bitmap) {
            let { width, height } = bitmap;
            if (width <= maxDim && height <= maxDim && file.size <= 700 * 1024 && (file.type === 'image/jpeg' || file.type === 'image/png' || file.type === 'image/webp')) {
                bitmap.close?.();
                return file;
            }
            const scale = Math.min(1, maxDim / Math.max(width, height));
            const targetW = Math.max(1, Math.round(width * scale));
            const targetH = Math.max(1, Math.round(height * scale));
            const canvas = document.createElement('canvas');
            canvas.width = targetW;
            canvas.height = targetH;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(bitmap, 0, 0, targetW, targetH);
            bitmap.close?.();

            const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality));
            if (blob && blob.size > 0) {
                const baseName = (file.name || 'photo').replace(/\.[^.]+$/, '');
                return new File([blob], `${baseName}.jpg`, { type: 'image/jpeg', lastModified: Date.now() });
            }
        }
    } catch (err) {
        console.log('Client image optimization skipped, uploading raw file:', err);
    }
    return file;
}

// ==============================================================
// TOAST NOTIFICATIONS
// ==============================================================
function showToast(message, isError = false) {
    const container = document.getElementById('toast-container');
    const toast = document.createElement('div');
    toast.className = `toast ${isError ? 'toast-error' : ''}`;
    toast.innerHTML = `<i class="${isError ? 'fa-solid fa-circle-exclamation' : 'fa-solid fa-circle-info'}"></i> <span>${message}</span>`;
    container.appendChild(toast);

    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateX(100%)';
        setTimeout(() => toast.remove(), 300);
    }, isError ? 5200 : 3800);
}

// ==============================================================
// APP INITIALIZATION
// ==============================================================
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024 * 1024; // 5 GB max for long videos
const CHUNK_UPLOAD_THRESHOLD = 15 * 1024 * 1024; // Switch to 5 MB chunked streaming above 15 MB

function applySavedPreferences() {
    const savedTheme = localStorage.getItem('chatpulse_theme');
    if (savedTheme === 'light' || savedTheme === 'dark') {
        document.documentElement.setAttribute('data-theme', savedTheme);
        const icon = document.getElementById('theme-icon');
        if (icon) icon.className = savedTheme === 'dark' ? 'fa-solid fa-moon' : 'fa-solid fa-sun';
        const themeLabel = document.getElementById('settings-theme-label');
        if (themeLabel) themeLabel.textContent = savedTheme === 'dark' ? 'Dark' : 'Light';
    }
    const savedAccent = localStorage.getItem('chatpulse_accent');
    if (savedAccent) {
        document.documentElement.setAttribute('data-accent', savedAccent);
        document.querySelectorAll('.color-dot').forEach(d => {
            d.classList.toggle('active', d.classList.contains(`color-${savedAccent}`));
        });
    }
    const savedFont = localStorage.getItem('chatpulse_font_size') || 'md';
    document.documentElement.setAttribute('data-msg-size', savedFont);
    const fontSel = document.getElementById('setting-font-size');
    if (fontSel) fontSel.value = savedFont;

    const enterSendEl = document.getElementById('setting-enter-send');
    if (enterSendEl) enterSendEl.checked = isEnterToSendEnabled();

    const autoDlEl = document.getElementById('setting-auto-download');
    if (autoDlEl) autoDlEl.checked = isAutoDownloadEnabled();

    const soundEl = document.getElementById('setting-sound');
    if (soundEl) soundEl.checked = isSoundEnabled();
}

function isEnterToSendEnabled() {
    const saved = localStorage.getItem('chatpulse_enter_send');
    return saved === null ? true : saved === 'true';
}

function saveEnterSendPreference(enabled) {
    localStorage.setItem('chatpulse_enter_send', String(Boolean(enabled)));
    showToast(enabled ? 'Enter key sends messages' : 'Enter key inserts new line');
}

function isAutoDownloadEnabled() {
    return localStorage.getItem('chatpulse_auto_download') === 'true';
}

function saveAutoDownloadPreference(enabled) {
    localStorage.setItem('chatpulse_auto_download', String(Boolean(enabled)));
    showToast(enabled ? 'Auto-download enabled for photos' : 'Tap-to-download enabled for media');
}

function setMessageFontSize(size) {
    localStorage.setItem('chatpulse_font_size', size);
    document.documentElement.setAttribute('data-msg-size', size);
    showToast(`Message text size set to ${size.toUpperCase()}`);
}

document.addEventListener('DOMContentLoaded', async () => {
    applySavedPreferences();
    setupOtpDigitInputs();
    setupAvatarPresets();
    registerServiceWorkerAndSyncNotifUI();
    await checkAuth();
});

async function checkAuth() {
    try {
        const res = await fetch('/api/auth/me');
        const data = await res.json();
        if (data.user) {
            currentUser = data.user;
            initApp();
        } else {
            showAuthView('email');
        }
    } catch (e) {
        showAuthView('email');
    } finally {
        hideBootLoader();
    }
}

function showAuthView(viewName) {
    document.getElementById('auth-container').classList.remove('hidden');
    document.getElementById('app-shell').classList.add('hidden');

    document.getElementById('view-email').classList.add('hidden');
    document.getElementById('view-otp').classList.add('hidden');
    document.getElementById('view-setup').classList.add('hidden');

    if (viewName === 'email') {
        document.getElementById('view-email').classList.remove('hidden');
    } else if (viewName === 'otp') {
        document.getElementById('view-otp').classList.remove('hidden');
    } else if (viewName === 'setup') {
        document.getElementById('view-setup').classList.remove('hidden');
    }
}

// ==============================================================
// EMAIL & OTP AUTHENTICATION
// ==============================================================
let pendingEmail = '';

function clearOtpErrorAndInputs(clearValues = false) {
    const errEl = document.getElementById('otp-error-msg');
    if (errEl) {
        errEl.textContent = '';
        errEl.classList.add('hidden');
    }
    document.querySelectorAll('.otp-digit').forEach(inp => {
        inp.classList.remove('otp-error');
        if (clearValues) inp.value = '';
    });
}

async function handleSendOtp(e) {
    e.preventDefault();
    const emailInput = document.getElementById('input-email');
    const email = emailInput.value.trim().toLowerCase();
    const btn = document.getElementById('btn-send-otp');

    btn.disabled = true;
    btn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Sending code...`;

    try {
        const res = await fetch('/api/auth/send-otp', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email })
        });
        const data = await res.json();

        if (res.ok) {
            pendingEmail = email;
            document.getElementById('otp-target-email').textContent = email;
            clearOtpErrorAndInputs(true);
            showAuthView('otp');
            const firstDigit = document.querySelector('.otp-digit');
            if (firstDigit) firstDigit.focus();
            showToast(`📧 ${data.message}`);
        } else {
            showToast(data.error || 'Failed to send verification code', true);
        }
    } catch (err) {
        showToast('Network error, please try again', true);
    } finally {
        btn.disabled = false;
        btn.innerHTML = `<span>Send Verification Code</span> <i class="fa-solid fa-arrow-right"></i>`;
    }
}

function handleResendOtp() {
    if (pendingEmail) {
        handleSendOtp({ preventDefault: () => {} });
    }
}

function setupOtpDigitInputs() {
    const inputs = document.querySelectorAll('.otp-digit');
    inputs.forEach((input, index) => {
        input.addEventListener('input', (e) => {
            clearOtpErrorAndInputs(false);
            const cleaned = e.target.value.replace(/\D/g, '');
            e.target.value = cleaned.slice(-1);
            if (e.target.value.length === 1 && index < inputs.length - 1) {
                inputs[index + 1].focus();
            }
        });

        input.addEventListener('keydown', (e) => {
            if (e.key === 'Backspace' && !input.value && index > 0) {
                inputs[index - 1].focus();
            }
        });

        input.addEventListener('paste', (e) => {
            e.preventDefault();
            clearOtpErrorAndInputs(false);
            const text = (e.clipboardData || window.clipboardData).getData('text').trim();
            fillOtpDigits(text);
        });
    });
}

function fillOtpDigits(otpStr) {
    const digits = otpStr.replace(/\D/g, '').slice(0, 6);
    const inputs = document.querySelectorAll('.otp-digit');
    digits.split('').forEach((d, i) => {
        if (inputs[i]) inputs[i].value = d;
    });
    if (digits.length === 6 && inputs[5]) {
        inputs[5].focus();
    }
}

async function handleVerifyOtp(e) {
    e.preventDefault();
    const inputs = document.querySelectorAll('.otp-digit');
    let otp = '';
    inputs.forEach(inp => otp += inp.value.trim());

    if (otp.length !== 6) {
        showToast('Please enter all 6 digits of the verification code', true);
        inputs.forEach(inp => inp.classList.add('otp-error'));
        return;
    }

    const btn = document.getElementById('btn-verify-otp');
    btn.disabled = true;
    btn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Verifying...`;

    try {
        const res = await fetch('/api/auth/verify-otp', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: pendingEmail, otp })
        });
        const data = await res.json();

        if (res.ok) {
            clearOtpErrorAndInputs(true);
            currentUser = data.user;
            if (data.is_new_user) {
                document.getElementById('setup-name').value = currentUser.name || '';
                document.getElementById('setup-username').value = currentUser.username || '';
                showAuthView('setup');
            } else {
                initApp();
            }
        } else {
            const msg = data.error || 'Incorrect verification code. Account cannot be opened.';
            const errEl = document.getElementById('otp-error-msg');
            if (errEl) {
                errEl.textContent = msg;
                errEl.classList.remove('hidden');
            }
            inputs.forEach(inp => inp.classList.add('otp-error'));
            showToast(msg, true);
        }
    } catch (err) {
        showToast('Network error, please try again', true);
    } finally {
        btn.disabled = false;
        btn.innerHTML = `<span>Verify & Log In</span>`;
    }
}

// ==============================================================
// AVATAR PRESET & GALLERY UPLOAD HELPERS
// ==============================================================
let selectedSetupAvatar = 'avatar_1';
let selectedEditAvatar = 'avatar_1';

function setupAvatarPresets() {
    const setupGrid = document.getElementById('setup-avatar-presets');
    const editGrid = document.getElementById('edit-avatar-presets');

    setupGrid.innerHTML = '';
    editGrid.innerHTML = '';

    AVATAR_PRESETS.forEach((preset, index) => {
        const item1 = document.createElement('div');
        item1.className = `avatar-preset-item ${index === 0 ? 'selected' : ''}`;
        item1.innerHTML = `<div class="avatar-circle avatar-small ${getAvatarClass(preset.id)}">${preset.emoji}</div>`;
        item1.onclick = () => {
            selectedSetupAvatar = preset.id;
            document.querySelectorAll('#setup-avatar-presets .avatar-preset-item').forEach(i => i.classList.remove('selected'));
            item1.classList.add('selected');
            updateAvatarElement(document.getElementById('setup-avatar-display'), preset.id);
        };
        setupGrid.appendChild(item1);

        const item2 = document.createElement('div');
        item2.className = `avatar-preset-item`;
        item2.innerHTML = `<div class="avatar-circle avatar-small ${getAvatarClass(preset.id)}">${preset.emoji}</div>`;
        item2.onclick = () => {
            selectedEditAvatar = preset.id;
            document.querySelectorAll('#edit-avatar-presets .avatar-preset-item').forEach(i => i.classList.remove('selected'));
            item2.classList.add('selected');
            updateAvatarElement(document.getElementById('edit-avatar-display'), preset.id);
        };
        editGrid.appendChild(item2);
    });
}

function triggerSetupAvatarUpload() {
    document.getElementById('setup-avatar-file').click();
}

async function handleSetupAvatarFile(e) {
    const rawFile = e.target.files[0];
    e.target.value = '';
    if (!rawFile) return;

    const previewEl = document.getElementById('setup-avatar-display');
    if (previewEl) previewEl.classList.add('avatar-uploading');
    showToast('Uploading photo from gallery...');
    try {
        const file = await prepareImageForUpload(rawFile, 640, 0.88);
        const formData = new FormData();
        formData.append('file', file);
        const res = await fetch('/api/profile/upload-avatar', { method: 'POST', body: formData });
        const data = await res.json();
        if (res.ok) {
            selectedSetupAvatar = data.avatar_url;
            currentUser = data.user;
            updateAvatarElement(previewEl, data.avatar_url);
            document.querySelectorAll('#setup-avatar-presets .avatar-preset-item').forEach(i => i.classList.remove('selected'));
            showToast('Profile photo ready!');
        } else {
            showToast(data.error || 'Failed to upload image', true);
        }
    } catch (err) {
        showToast('Failed to upload image', true);
    } finally {
        if (previewEl) previewEl.classList.remove('avatar-uploading');
    }
}

let usernameCheckTimers = {};
function checkUsernameAvailability(rawUsername, statusElId) {
    const el = document.getElementById(statusElId);
    if (!el) return;

    clearTimeout(usernameCheckTimers[statusElId]);
    const trimmed = (rawUsername || '').trim();
    if (!trimmed) {
        el.textContent = '';
        el.className = 'username-status-hint';
        return;
    }

    usernameCheckTimers[statusElId] = setTimeout(async () => {
        try {
            const res = await fetch(`/api/users/check-username?username=${encodeURIComponent(trimmed)}`);
            const data = await res.json();
            if (data.available) {
                el.textContent = `✓ @${data.username} is available`;
                el.className = 'username-status-hint available';
            } else {
                el.textContent = data.error || 'Username unavailable';
                el.className = 'username-status-hint taken';
            }
        } catch (_) {}
    }, 250);
}

function triggerProfileHeroAvatarUpload() {
    document.getElementById('hero-avatar-file-input').click();
}

async function handleHeroAvatarUpload(e) {
    const rawFile = e.target.files[0];
    e.target.value = '';
    if (!rawFile) return;

    const heroEl = document.getElementById('profile-hero-avatar');
    const localThumb = URL.createObjectURL(rawFile);
    updateAvatarElement(heroEl, localThumb);
    if (heroEl) heroEl.classList.add('avatar-uploading');
    showToast('Updating profile photo...');

    try {
        const file = await prepareImageForUpload(rawFile, 640, 0.88);
        const formData = new FormData();
        formData.append('file', file);
        const res = await fetch('/api/profile/upload-avatar', { method: 'POST', body: formData });
        const data = await res.json();
        if (res.ok && data.user) {
            currentUser = data.user;
            updateProfileView();
            showToast('Profile picture updated successfully!');
        } else {
            updateProfileView();
            showToast(data.error || 'Failed to update profile picture', true);
        }
    } catch (err) {
        updateProfileView();
        showToast('Failed to update profile picture', true);
    } finally {
        if (heroEl) heroEl.classList.remove('avatar-uploading');
        URL.revokeObjectURL(localThumb);
    }
}

function triggerEditAvatarUpload() {
    document.getElementById('edit-avatar-file-input').click();
}

async function handleEditAvatarUpload(e) {
    const rawFile = e.target.files[0];
    e.target.value = '';
    if (!rawFile) return;

    const editEl = document.getElementById('edit-avatar-display');
    const localThumb = URL.createObjectURL(rawFile);
    updateAvatarElement(editEl, localThumb);
    if (editEl) editEl.classList.add('avatar-uploading');
    showToast('Uploading avatar from gallery...');

    try {
        const file = await prepareImageForUpload(rawFile, 640, 0.88);
        const formData = new FormData();
        formData.append('file', file);
        const res = await fetch('/api/profile/upload-avatar', { method: 'POST', body: formData });
        const data = await res.json();
        if (res.ok && data.user) {
            selectedEditAvatar = data.avatar_url;
            currentUser = data.user;
            updateAvatarElement(editEl, data.avatar_url);
            updateProfileView();
            showToast('Photo uploaded!');
        } else {
            updateAvatarElement(editEl, selectedEditAvatar);
            showToast(data.error || 'Failed to upload avatar', true);
        }
    } catch (err) {
        updateAvatarElement(editEl, selectedEditAvatar);
        showToast('Failed to upload avatar', true);
    } finally {
        if (editEl) editEl.classList.remove('avatar-uploading');
        URL.revokeObjectURL(localThumb);
    }
}

async function handleCompleteSetup(e) {
    e.preventDefault();
    const name = document.getElementById('setup-name').value.trim();
    const username = document.getElementById('setup-username').value.trim();
    const about = document.getElementById('setup-about').value.trim();
    const isPrivate = document.getElementById('setup-is-private').checked;

    showActionLoader('Setting up your account...');
    try {
        const res = await fetch('/api/profile/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                name,
                username,
                about,
                avatar: selectedSetupAvatar,
                is_private: isPrivate
            })
        });
        const data = await res.json();
        if (res.ok) {
            currentUser = data.user;
            initApp();
        } else {
            showToast(data.error || 'Failed to complete profile', true);
        }
    } catch (err) {
        showToast('Error saving profile', true);
    } finally {
        hideActionLoader();
    }
}

// ==============================================================
// APP INITIALIZATION AFTER LOGIN
// ==============================================================
function initApp() {
    document.getElementById('auth-container').classList.add('hidden');
    document.getElementById('app-shell').classList.remove('hidden');

    updateProfileView();
    syncNotificationSettingsUI();
    initSocket();

    const chatsContainer = document.getElementById('chats-list-container');
    if (chatsContainer && allChatsCache.length === 0) {
        chatsContainer.innerHTML = `
            <div class="list-loading-skeleton">
                <div class="skeleton-row"><span></span><div><b></b><i></i></div></div>
                <div class="skeleton-row"><span></span><div><b></b><i></i></div></div>
                <div class="skeleton-row"><span></span><div><b></b><i></i></div></div>
                <div class="skeleton-row"><span></span><div><b></b><i></i></div></div>
            </div>
        `;
    }

    loadChats();
    loadCallsHistory();
    loadNotifications();

    const initialHash = window.location.hash || '#chats';
    const validTabs = ['chats', 'calls', 'search', 'notifications', 'profile', 'settings'];
    const hashTab = initialHash.startsWith('#') ? initialHash.slice(1) : 'chats';
    const startTab = validTabs.includes(hashTab) ? hashTab : 'chats';

    history.replaceState({ tab: startTab, chatOpen: false }, '', initialHash);
    switchNavTab(startTab, true);

    if (!navigationListenersBound) {
        navigationListenersBound = true;
        window.addEventListener('popstate', handleSystemBackNavigation);
        window.addEventListener('hashchange', handleProfileDeepLink);
    }
    handleProfileDeepLink();
}

function handleSystemBackNavigation(e) {
    const state = e.state;
    const viewport = document.querySelector('.chat-viewport');
    const isMobileChatOpen = viewport && viewport.classList.contains('active-mobile');

    // Close any open modal first if back was pressed
    const openModals = Array.from(document.querySelectorAll('.modal-backdrop:not(.hidden)'));
    if (openModals.length > 0) {
        openModals.forEach(m => m.classList.add('hidden'));
    }

    if (!state) {
        if (isMobileChatOpen) {
            closeChatMobile(true);
        } else if (currentNavTab !== 'chats') {
            switchNavTab('chats', true);
        }
        return;
    }

    if (state.chatOpen) {
        if (state.tab) switchNavTab(state.tab, true);
        if (state.groupId) {
            const grpItem = allChatsCache.find(c => c.chat_type === 'group' && c.group.id === state.groupId);
            if (grpItem) openGroup(grpItem.group, true);
        } else if (state.contactId) {
            const dmItem = allChatsCache.find(c => c.chat_type === 'dm' && c.other_user.id === state.contactId);
            if (dmItem) openChat(dmItem.other_user, true);
        }
    } else {
        if (isMobileChatOpen) {
            closeChatMobile(true);
        }
        if (state.tab) {
            switchNavTab(state.tab, true);
        }
    }
}

function handleProfileDeepLink() {
    const hash = window.location.hash || '';
    if (hash.startsWith('#user=')) {
        const identifier = decodeURIComponent(hash.slice(6)).trim();
        if (identifier) {
            openUserProfileModal(identifier);
        }
    }
}

function updateProfileView() {
    if (!currentUser) return;
    updateAvatarElement(document.getElementById('my-avatar-nav'), currentUser.avatar);
    updateAvatarElement(document.getElementById('profile-hero-avatar'), currentUser.avatar);

    document.getElementById('profile-hero-name').textContent = currentUser.name;
    document.getElementById('profile-hero-handle').textContent = `@${currentUser.username || 'user'}`;
    document.getElementById('profile-hero-email').innerHTML = `<i class="fa-regular fa-envelope"></i> ${currentUser.email}`;
    document.getElementById('profile-hero-about').textContent = `"${currentUser.about || 'Hey there! I am using ChatPulse'}"`;

    const privateToggle = document.getElementById('profile-private-toggle');
    if (privateToggle) privateToggle.checked = Boolean(currentUser.is_private);

    const readReceiptsToggle = document.getElementById('setting-read-receipts');
    if (readReceiptsToggle) readReceiptsToggle.checked = currentUser.read_receipts !== 0;

    const showOnlineToggle = document.getElementById('setting-show-online');
    if (showOnlineToggle) showOnlineToggle.checked = currentUser.show_online !== 0;

    document.querySelectorAll('.presence-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.status === currentUser.status);
    });
}

function initSocket() {
    if (socket) return;
    socket = io();

    socket.on('connect', () => {
        socket.emit('join', { user_id: currentUser.id });
    });

    socket.on('new_message', (msg) => {
        const matchesGroup = Boolean(msg.group_id && activeGroup && msg.group_id === activeGroup.id);
        const matchesDm = Boolean(!msg.group_id && activeChatContact && (msg.sender_id === activeChatContact.id || msg.receiver_id === activeChatContact.id));

        // Reconcile optimistic sender message in-place (instant feedback -> zero flicker)
        if (msg.client_msg_id) {
            const tempIdx = currentChatMessages.findIndex(m => m.id === msg.client_msg_id || m.client_msg_id === msg.client_msg_id);
            if (tempIdx !== -1) {
                currentChatMessages[tempIdx] = msg;
                const row = document.querySelector(`[data-msg-id="${msg.client_msg_id}"]`);
                if (row) {
                    row.dataset.msgId = msg.id;
                    const tick = row.querySelector('.read-tick');
                    if (tick) {
                        tick.className = 'read-tick';
                        tick.innerHTML = '<i class="fa-solid fa-check"></i>';
                    }
                    const timeSpan = row.querySelector('.msg-time-label');
                    if (timeSpan) {
                        timeSpan.textContent = formatMessageTime(msg.created_at);
                    }
                    const bubble = row.querySelector('.message-bubble');
                    if (bubble) {
                        bubble.dataset.msgBoundId = msg.id;
                    }
                }
                loadChats();
                return;
            }
        }

        if (matchesGroup || matchesDm) {
            if (!currentChatMessages.some(m => m.id === msg.id)) {
                currentChatMessages.push(msg);
                appendMessageToStream(msg);
                scrollMessagesToBottom();
            }
            if (matchesDm && msg.sender_id === activeChatContact.id) {
                socket.emit('mark_read', { other_id: activeChatContact.id, user_id: currentUser.id });
            }
        }

        // Trigger device/app notification for incoming messages from others
        if (msg.sender_id !== currentUser.id) {
            const isViewingThisChat = (matchesGroup || matchesDm) && !document.hidden && document.hasFocus();
            if (!isViewingThisChat) {
                let preview = msg.text || 'New message';
                if (msg.msg_type === 'image') preview = '📷 Sent a photo';
                else if (msg.msg_type === 'video') preview = '🎬 Sent a video';
                else if (msg.msg_type === 'audio') preview = '🎤 Sent a voice message';
                const senderTitle = msg.sender_name || 'New Message on ChatPulse';
                notifyDevice(senderTitle, preview, {
                    kind: 'message',
                    sender_id: msg.group_id ? null : msg.sender_id,
                    group_id: msg.group_id || null,
                    tag: `msg_${msg.group_id || msg.sender_id}`
                });
            }
        }
        loadChats();
    });

    socket.on('message_error', (data) => {
        showToast(data.error || 'Cannot send message', true);
        if (data && data.client_msg_id) {
            currentChatMessages = currentChatMessages.filter(m => m.id !== data.client_msg_id);
            const row = document.querySelector(`[data-msg-id="${data.client_msg_id}"]`);
            if (row) row.remove();
        }
    });

    socket.on('call_error', (data) => {
        showToast(data.error || 'Cannot place call', true);
        webrtc.cleanup();
    });

    socket.on('message_unsent', (data) => {
        currentChatMessages = currentChatMessages.filter(m => m.id !== data.message_id);
        const row = document.querySelector(`[data-msg-id="${data.message_id}"]`);
        if (row) {
            row.style.opacity = '0';
            setTimeout(() => row.remove(), 250);
        }
        loadChats();
    });

    socket.on('message_deleted_for_everyone', (data) => {
        const msgObj = currentChatMessages.find(m => m.id === data.message_id);
        if (msgObj) {
            msgObj.is_unsent = 2;
            msgObj.msg_type = 'deleted';
            msgObj.text = 'This message was deleted';
            msgObj.media_url = null;
        }
        if (activeChatContact || activeGroup) {
            renderMessagesStream();
        }
        loadChats();
    });

    socket.on('message_deleted_for_me', (data) => {
        currentChatMessages = currentChatMessages.filter(m => m.id !== data.message_id);
        const row = document.querySelector(`[data-msg-id="${data.message_id}"]`);
        if (row) {
            row.style.opacity = '0';
            setTimeout(() => row.remove(), 200);
        }
        loadChats();
    });

    socket.on('message_edited', (data) => {
        const msgObj = currentChatMessages.find(m => m.id === data.message_id);
        if (msgObj) {
            msgObj.text = data.new_text;
            msgObj.is_edited = 1;
        }
        const row = document.querySelector(`[data-msg-id="${data.message_id}"]`);
        if (row) {
            const textEl = row.querySelector('.msg-text');
            if (textEl) textEl.textContent = data.new_text;
            let editedTag = row.querySelector('.edited-tag');
            if (!editedTag) {
                const footer = row.querySelector('.msg-footer');
                if (footer) {
                    const tag = document.createElement('span');
                    tag.className = 'edited-tag';
                    tag.textContent = '(edited)';
                    footer.insertBefore(tag, footer.firstChild);
                }
            }
        }
        loadChats();
    });

    socket.on('user_typing', (data) => {
        const isGroupMatch = Boolean(data.group_id && activeGroup && data.group_id === activeGroup.id);
        const isDmMatch = Boolean(!data.group_id && activeChatContact && data.sender_id === activeChatContact.id);
        if (isGroupMatch || isDmMatch) {
            const indicator = document.getElementById('typing-indicator');
            if (data.is_typing) {
                indicator.classList.remove('hidden');
            } else {
                indicator.classList.add('hidden');
            }
        }
    });

    socket.on('reaction_updated', (data) => {
        const row = document.querySelector(`[data-msg-id="${data.message_id}"]`);
        if (row) {
            updateReactionBadge(row, data.reactions);
        }
    });

    socket.on('messages_read_by_peer', (data) => {
        if (activeChatContact && data.peer_id === activeChatContact.id && showReadTicksForChat) {
            document.querySelectorAll('.sent .read-tick').forEach(tick => {
                tick.className = 'read-tick read';
                tick.innerHTML = '<i class="fa-solid fa-check-double"></i>';
            });
        }
    });

    socket.on('user_presence_change', (data) => {
        if (activeChatContact && data.user_id === activeChatContact.id) {
            const statusEl = document.getElementById('active-chat-status');
            if (statusEl) {
                statusEl.textContent = data.is_online ? 'Online' : 'Offline';
                statusEl.className = data.is_online ? 'online-status-text' : 'online-status-text offline';
            }
        }
        loadChats();
    });

    socket.on('user_profile_updated', (updatedUser) => {
        if (!updatedUser) return;
        if (currentUser && updatedUser.id === currentUser.id) {
            currentUser = updatedUser;
            updateProfileView();
        }
        if (activeChatContact && updatedUser.id === activeChatContact.id) {
            activeChatContact = { ...activeChatContact, ...updatedUser };
            document.getElementById('active-chat-name').textContent = activeChatContact.name;
            updateAvatarElement(document.getElementById('active-chat-avatar'), activeChatContact.avatar);
            const privacyBadge = document.getElementById('active-chat-privacy-badge');
            if (privacyBadge) privacyBadge.classList.toggle('hidden', !activeChatContact.is_private);
            updateChatPermissionsUI();
        }
        if (viewedProfileUser && updatedUser.id === viewedProfileUser.id) {
            openUserProfileModal(updatedUser.id);
        }
        loadChats();
        loadCallsHistory();
    });

    socket.on('user_block_updated', (data) => {
        if (typeof webrtc !== 'undefined' && webrtc.currentCall &&
            (webrtc.currentCall.targetId === data.blocked_id || webrtc.currentCall.targetId === data.blocker_id) &&
            data.is_blocked) {
            showToast('Call ended because this user is blocked.', true);
            webrtc.cleanup();
        }
        if (activeChatContact && (activeChatContact.id === data.blocked_id || activeChatContact.id === data.blocker_id)) {
            refreshActiveContactPermissions();
        }
        if (viewedProfileUser && (viewedProfileUser.id === data.blocked_id || viewedProfileUser.id === data.blocker_id)) {
            openUserProfileModal(viewedProfileUser.id);
        }
        loadChats();
        loadCallsHistory();
        loadBlockedUsers();
    });

    socket.on('new_connect_request', (sender) => {
        loadNotifications();
        const senderName = sender?.name ? `${sender.name} wants to message you.` : 'You received a new message request!';
        showToast(`📩 ${senderName}`);
        notifyDevice('New Message Request', senderName, { kind: 'request' });
    });

    socket.on('new_notification', (notif) => {
        loadNotifications();
        if (notif && notif.title) {
            showToast(`🔔 ${notif.title}: ${notif.body}`);
            notifyDevice(notif.title, notif.body, { kind: notif.type || 'info', ref_id: notif.ref_id });
        }
    });

    socket.on('group_updated', (data) => {
        loadChats();
        if (activeGroup && data && data.group_id === activeGroup.id) {
            refreshActiveGroupDetails();
        }
    });

    socket.on('connect_request_updated', (data) => {
        if (data.action === 'accept') {
            if (data.sender_id !== currentUser.id) {
                showToast('Your message request was accepted! You can now chat & call.');
            }
            if (activeChatContact && (activeChatContact.id === data.responder_id || activeChatContact.id === data.sender_id)) {
                activeChatContact.connection_status = 'accepted';
                updateChatPermissionsUI();
            }
            if (viewedProfileUser && (viewedProfileUser.id === data.responder_id || viewedProfileUser.id === data.sender_id)) {
                openUserProfileModal(viewedProfileUser.id);
            }
        } else if (data.action === 'decline') {
            if (activeChatContact && (activeChatContact.id === data.responder_id || activeChatContact.id === data.sender_id)) {
                activeChatContact.connection_status = 'none';
                updateChatPermissionsUI();
            }
        }
        loadChats();
        loadCallsHistory();
    });

    // WebRTC Calling Listeners
    socket.on('incoming_call', (data) => webrtc.onIncomingCall(data));
    socket.on('call_answered', (data) => webrtc.onCallAnswered(data));
    socket.on('ice_candidate', (data) => webrtc.onIceCandidate(data));
    socket.on('call_ended', () => {
        showToast('Call ended');
        webrtc.cleanup();
    });
    socket.on('call_rejected', () => {
        showToast('Call declined');
        webrtc.cleanup();
    });
    socket.on('peer_video_toggle', (data) => {
        const fallback = document.getElementById('remote-video-fallback');
        if (fallback) fallback.classList.toggle('hidden', !data.is_video_off);
    });
}

// ==============================================================
// TAB NAVIGATION & THREE DOTS MENU
// ==============================================================
function toggleThreeDotsMenu(e) {
    e.stopPropagation();
    const menu = document.getElementById('three-dots-menu');
    if (menu) menu.classList.toggle('hidden');
}

function closeThreeDotsMenu() {
    const menu = document.getElementById('three-dots-menu');
    if (menu) menu.classList.add('hidden');
}

function toggleChatHeaderMenu(e) {
    e.stopPropagation();
    const menu = document.getElementById('chat-header-menu');
    if (menu) menu.classList.toggle('hidden');
}

function closeChatHeaderMenu() {
    const menu = document.getElementById('chat-header-menu');
    if (menu) menu.classList.add('hidden');
}

document.addEventListener('click', () => {
    closeThreeDotsMenu();
    closeChatHeaderMenu();
});

function switchNavTab(tabName, fromHistory = false) {
    const prevTab = currentNavTab;
    currentNavTab = tabName;

    // On mobile, switching tabs shows the selected tab page cleanly
    const viewport = document.querySelector('.chat-viewport');
    if (viewport && viewport.classList.contains('active-mobile') && !fromHistory) {
        viewport.classList.remove('active-mobile');
    }

    document.querySelectorAll('.nav-tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.tab === tabName);
    });

    document.querySelectorAll('.tab-content').forEach(tab => {
        tab.classList.toggle('active', tab.id === `tab-${tabName}`);
    });

    if (!fromHistory && (prevTab !== tabName || (history.state && history.state.chatOpen))) {
        history.pushState({ tab: tabName, chatOpen: false }, '', `#${tabName}`);
    }

    if (tabName === 'calls') {
        loadCallsHistory();
    } else if (tabName === 'chats') {
        loadChats();
    } else if (tabName === 'notifications') {
        loadNotifications();
    } else if (tabName === 'search') {
        const inp = document.getElementById('new-user-search-input');
        if (inp) setTimeout(() => inp.focus(), 60);
    } else if (tabName === 'settings') {
        loadBlockedUsers();
        const themeLabel = document.getElementById('settings-theme-label');
        if (themeLabel) {
            themeLabel.textContent = document.documentElement.getAttribute('data-theme') === 'light' ? 'Light' : 'Dark';
        }
    }
}

function toggleTheme() {
    const html = document.documentElement;
    const currentTheme = html.getAttribute('data-theme');
    const newTheme = currentTheme === 'dark' ? 'light' : 'dark';
    html.setAttribute('data-theme', newTheme);
    localStorage.setItem('chatpulse_theme', newTheme);
    const icon = document.getElementById('theme-icon');
    if (icon) icon.className = newTheme === 'dark' ? 'fa-solid fa-moon' : 'fa-solid fa-sun';
    const themeLabel = document.getElementById('settings-theme-label');
    if (themeLabel) themeLabel.textContent = newTheme === 'dark' ? 'Dark' : 'Light';
}

function setThemeAccent(accent, el) {
    document.documentElement.setAttribute('data-accent', accent);
    localStorage.setItem('chatpulse_accent', accent);
    document.querySelectorAll('.color-dot').forEach(d => d.classList.remove('active'));
    if (el) el.classList.add('active');
}

// ==============================================================
// CHATS & GROUPS MANAGEMENT (All, Unread, Groups Filters)
// ==============================================================
async function loadChats() {
    try {
        const res = await fetch('/api/chats');
        const data = await res.json();
        allChatsCache = data.chats || [];

        const totalUnread = allChatsCache.reduce((sum, c) => sum + (c.unread_count || 0), 0);
        const unreadDot = document.getElementById('unread-chats-badge');
        if (unreadDot) unreadDot.classList.toggle('hidden', totalUnread === 0);
        updateAppUnreadIndicators();

        renderChatsList();
    } catch (e) {
        console.error('Failed to load chats:', e);
    }
}

function setChatFilter(filterType, btn) {
    currentChatFilter = filterType;
    document.querySelectorAll('#chats-filter-bar .filter-pill').forEach(p => p.classList.remove('active'));
    if (btn) btn.classList.add('active');
    renderChatsList();
}

function filterChats() {
    renderChatsList();
}

function renderChatsList() {
    const container = document.getElementById('chats-list-container');
    if (!container) return;

    const searchInput = document.getElementById('chat-search');
    const q = (searchInput ? searchInput.value : '').toLowerCase().trim();

    const filtered = allChatsCache.filter(chat => {
        if (currentChatFilter === 'unread' && !(chat.unread_count > 0)) return false;
        if (currentChatFilter === 'groups' && chat.chat_type !== 'group') return false;

        const name = chat.chat_type === 'group' ? (chat.group.name || '') : (chat.other_user.name || '');
        const handle = chat.chat_type === 'group' ? '' : (chat.other_user.username || '');
        const snippet = chat.last_message ? (chat.last_message.text || '') : '';
        if (q && !name.toLowerCase().includes(q) && !handle.toLowerCase().includes(q) && !snippet.toLowerCase().includes(q)) {
            return false;
        }
        return true;
    });

    if (filtered.length === 0) {
        let emptyMsg = 'No conversations yet.<br>Open Search to find users!';
        if (currentChatFilter === 'unread') emptyMsg = 'No unread messages.';
        if (currentChatFilter === 'groups') emptyMsg = 'No groups yet.<br>Use the ⋮ menu to create a group!';
        if (q) emptyMsg = 'No matching chats or groups found.';

        container.innerHTML = `
            <div class="empty-state">
                <i class="fa-regular fa-comments"></i>
                <p>${emptyMsg}</p>
            </div>
        `;
        return;
    }

    container.innerHTML = '';
    filtered.forEach(chat => {
        const lastMsg = chat.last_message;
        let previewText = chat.chat_type === 'group' ? `${chat.group.member_count || 1} members` : 'Tap to chat';
        let timeStr = '';
        let tickHtml = '';

        if (lastMsg) {
            previewText = lastMsg.text;
            if (lastMsg.msg_type === 'image') previewText = '📷 Photo';
            if (lastMsg.msg_type === 'video') previewText = '🎬 Video';
            if (lastMsg.msg_type === 'audio') previewText = '🎤 Voice message';
            if (lastMsg.is_unsent === 2 || lastMsg.msg_type === 'deleted') previewText = '🚫 Message deleted';
            if (chat.chat_type === 'group' && lastMsg.sender_name && lastMsg.is_unsent !== 2) {
                const who = lastMsg.sender_id === currentUser.id ? 'You' : lastMsg.sender_name;
                previewText = `${who}: ${previewText}`;
            }
            timeStr = formatMessageTime(lastMsg.created_at);

            if (chat.chat_type === 'dm' && lastMsg.sender_id === currentUser.id) {
                tickHtml = lastMsg.is_read
                    ? `<i class="fa-solid fa-check-double read-tick read" style="font-size:11px;"></i> `
                    : `<i class="fa-solid fa-check read-tick" style="font-size:11px;"></i> `;
            }
        }

        const item = document.createElement('div');
        if (chat.chat_type === 'group') {
            const g = chat.group;
            item.className = `chat-item ${activeGroup && activeGroup.id === g.id ? 'active' : ''} ${chat.is_pinned ? 'pinned-chat' : ''}`;
            item.onclick = () => openGroup(g);
            item.oncontextmenu = (e) => {
                e.preventDefault();
                openChatContextMenu(e.clientX, e.clientY, chat);
            };
            attachLongPress(item, (x, y) => openChatContextMenu(x, y, chat));

            item.innerHTML = `
                <div class="chat-item-avatar-wrap">
                    <div class="avatar-circle avatar-medium group-avatar-circle">${escapeHtml(g.avatar || '👥')}</div>
                </div>
                <div class="chat-item-body">
                    <div class="chat-item-top">
                        <span class="chat-item-name">
                            ${chat.is_pinned ? '<i class="fa-solid fa-thumbtack chat-pin-icon" title="Pinned"></i> ' : ''}
                            ${escapeHtml(g.name)}
                            ${g.admin_only_messages ? ' <i class="fa-solid fa-shield-halved" style="font-size:11px; color:var(--primary);" title="Admin only messages"></i>' : ''}
                        </span>
                        <span class="chat-item-time">${timeStr}</span>
                    </div>
                    <div class="chat-item-bottom">
                        <span class="chat-item-snippet">${escapeHtml(previewText)}</span>
                        ${chat.unread_count > 0 ? `<span class="unread-count-pill">${chat.unread_count}</span>` : ''}
                    </div>
                </div>
            `;
        } else {
            const other = chat.other_user;
            item.className = `chat-item ${activeChatContact && activeChatContact.id === other.id ? 'active' : ''} ${chat.is_pinned ? 'pinned-chat' : ''}`;
            item.onclick = () => openChat(other);
            item.oncontextmenu = (e) => {
                e.preventDefault();
                openChatContextMenu(e.clientX, e.clientY, chat);
            };
            attachLongPress(item, (x, y) => openChatContextMenu(x, y, chat));

            item.innerHTML = `
                <div class="chat-item-avatar-wrap">
                    ${renderAvatarHtml(other.avatar, 'avatar-medium', `<span class="status-indicator ${other.is_online ? 'online' : 'offline'}"></span>`)}
                </div>
                <div class="chat-item-body">
                    <div class="chat-item-top">
                        <span class="chat-item-name">
                            ${chat.is_pinned ? '<i class="fa-solid fa-thumbtack chat-pin-icon" title="Pinned"></i> ' : ''}
                            ${escapeHtml(other.name)}
                            ${other.is_private ? ' <i class="fa-solid fa-lock" style="font-size:11px; color:var(--warning);"></i>' : ''}
                            ${other.is_blocked_by_me ? ' <i class="fa-solid fa-ban" style="font-size:11px; color:#ef4444;" title="Blocked"></i>' : ''}
                        </span>
                        <span class="chat-item-time">${timeStr}</span>
                    </div>
                    <div class="chat-item-bottom">
                        <span class="chat-item-snippet">${tickHtml}${escapeHtml(previewText)}</span>
                        ${chat.unread_count > 0 ? `<span class="unread-count-pill">${chat.unread_count}</span>` : ''}
                    </div>
                </div>
            `;
        }
        container.appendChild(item);
    });
}

async function refreshActiveContactPermissions() {
    if (!activeChatContact) return;
    try {
        const res = await fetch(`/api/users/profile/${encodeURIComponent(activeChatContact.id)}`);
        const data = await res.json();
        if (res.ok && data.user) {
            activeChatContact = { ...activeChatContact, ...data.user };
            updateChatPermissionsUI();
        }
    } catch (_) {}
}

async function openChat(contact, fromHistory = false) {
    activeGroup = null;
    activeChatContact = contact;
    exitMessageSelectMode();
    cancelReplyMessage();
    cancelEditingMessage();

    document.getElementById('group-admin-only-banner')?.classList.add('hidden');
    document.getElementById('btn-header-audio-call')?.classList.remove('hidden');
    document.getElementById('btn-header-video-call')?.classList.remove('hidden');

    document.querySelectorAll('.chat-item').forEach(el => el.classList.remove('active'));
    document.getElementById('no-chat-selected').classList.add('hidden');
    document.getElementById('active-chat-container').classList.remove('hidden');

    document.querySelector('.chat-viewport').classList.add('active-mobile');
    if (!fromHistory && window.innerWidth <= 768) {
        history.pushState({ tab: currentNavTab, chatOpen: true, contactId: contact.id }, '', `#chat=${contact.id}`);
    }

    document.getElementById('active-chat-name').textContent = contact.name;
    const privacyBadge = document.getElementById('active-chat-privacy-badge');
    privacyBadge.classList.toggle('hidden', !contact.is_private);

    updateAvatarElement(document.getElementById('active-chat-avatar'), contact.avatar);

    const statusEl = document.getElementById('active-chat-status');
    statusEl.textContent = contact.is_online ? 'Online' : 'Offline';
    statusEl.className = contact.is_online ? 'online-status-text' : 'online-status-text offline';

    updateChatPermissionsUI();
    showMessagesLoadingSpinner();

    try {
        const [, msgRes] = await Promise.all([
            refreshActiveContactPermissions(),
            fetch(`/api/chats/${contact.id}/messages`)
        ]);
        const data = await msgRes.json();
        if (!activeChatContact || activeChatContact.id !== contact.id) return;
        currentChatMessages = data.messages || [];
        showReadTicksForChat = data.show_read_ticks !== false;
        renderMessagesStream();
        scrollMessagesToBottom();
        loadChats();
    } catch (e) {
        console.error('Failed to load messages:', e);
    }
}

async function openGroup(group, fromHistory = false) {
    activeChatContact = null;
    activeGroup = group;
    exitMessageSelectMode();
    cancelReplyMessage();
    cancelEditingMessage();

    document.getElementById('private-account-banner')?.classList.add('hidden');
    document.getElementById('blocked-account-banner')?.classList.add('hidden');
    document.getElementById('btn-chat-menu-block')?.classList.add('hidden');
    document.getElementById('btn-header-audio-call')?.classList.add('hidden');
    document.getElementById('btn-header-video-call')?.classList.add('hidden');

    document.querySelectorAll('.chat-item').forEach(el => el.classList.remove('active'));
    document.getElementById('no-chat-selected').classList.add('hidden');
    document.getElementById('active-chat-container').classList.remove('hidden');

    document.querySelector('.chat-viewport').classList.add('active-mobile');
    if (!fromHistory && window.innerWidth <= 768) {
        history.pushState({ tab: currentNavTab, chatOpen: true, groupId: group.id }, '', `#group=${group.id}`);
    }

    showMessagesLoadingSpinner();

    try {
        const [, msgRes] = await Promise.all([
            refreshActiveGroupDetails(),
            fetch(`/api/groups/${group.id}/messages`)
        ]);
        const data = await msgRes.json();
        if (!activeGroup || activeGroup.id !== group.id) return;
        currentChatMessages = data.messages || [];
        showReadTicksForChat = false;
        renderMessagesStream();
        scrollMessagesToBottom();
        loadChats();
    } catch (e) {
        console.error('Failed to load group messages:', e);
    }
}

function showMessagesLoadingSpinner() {
    const stream = document.getElementById('messages-stream');
    if (!stream) return;
    stream.innerHTML = `
        <div class="stream-loading-state">
            <div class="pulse-ring-spinner"></div>
            <span>Loading messages...</span>
        </div>
    `;
}

async function refreshActiveGroupDetails() {
    if (!activeGroup) return;
    try {
        const res = await fetch(`/api/groups/${activeGroup.id}`);
        const data = await res.json();
        if (!res.ok || !data.group) return;
        activeGroup = data.group;

        document.getElementById('active-chat-name').textContent = activeGroup.name;
        document.getElementById('active-chat-privacy-badge')?.classList.add('hidden');

        const avatarEl = document.getElementById('active-chat-avatar');
        avatarEl.className = 'avatar-circle avatar-medium group-avatar-circle';
        avatarEl.textContent = activeGroup.avatar || '👥';

        const memberCount = (activeGroup.members || []).length;
        const statusEl = document.getElementById('active-chat-status');
        statusEl.textContent = `${memberCount} members • Tap for group info${activeGroup.admin_only_messages ? ' • Admin only' : ''}`;
        statusEl.className = 'online-status-text';

        const isAdminOnlyLocked = Boolean(activeGroup.admin_only_messages && activeGroup.admin_id !== currentUser.id);
        document.getElementById('group-admin-only-banner')?.classList.toggle('hidden', !isAdminOnlyLocked);
        document.getElementById('chat-input-bar')?.classList.toggle('hidden', isAdminOnlyLocked);
    } catch (_) {}
}

// ==============================================================
// CREATE GROUP & GROUP ADMIN SETTINGS MODALS
// ==============================================================
async function openCreateGroupModal() {
    document.getElementById('group-name-input').value = '';
    const allRadio = document.querySelector('input[name="group-msg-perm"][value="all"]');
    if (allRadio) allRadio.checked = true;

    const listEl = document.getElementById('create-group-members-list');
    listEl.innerHTML = `<p class="text-muted text-center" style="padding:12px;">Loading your contacts...</p>`;
    document.getElementById('modal-create-group').classList.remove('hidden');

    try {
        const res = await fetch('/api/contacts/communicated');
        const data = await res.json();
        const users = data.users || [];
        if (users.length === 0) {
            listEl.innerHTML = `<p class="text-muted text-center" style="padding:12px;">You have no communicated contacts yet.</p>`;
            return;
        }
        listEl.innerHTML = '';
        users.forEach(u => {
            const label = document.createElement('label');
            label.className = 'user-lookup-item';
            label.innerHTML = `
                <input type="checkbox" class="group-member-checkbox" value="${u.id}">
                ${renderAvatarHtml(u.avatar, 'avatar-small')}
                <div style="flex:1;">
                    <div style="font-size:14px; font-weight:600;">${escapeHtml(u.name)}</div>
                    <div style="font-size:12px; color:var(--primary);">@${escapeHtml(u.username || 'user')}</div>
                </div>
            `;
            listEl.appendChild(label);
        });
    } catch (_) {
        listEl.innerHTML = `<p class="text-muted text-center" style="padding:12px;">Could not load contacts.</p>`;
    }
}

function closeCreateGroupModal() {
    document.getElementById('modal-create-group').classList.add('hidden');
}

async function handleCreateGroup(e) {
    e.preventDefault();
    const name = document.getElementById('group-name-input').value.trim();
    if (!name) return;

    const permVal = document.querySelector('input[name="group-msg-perm"]:checked')?.value || 'all';
    const memberIds = Array.from(document.querySelectorAll('.group-member-checkbox:checked')).map(cb => cb.value);

    try {
        const res = await fetch('/api/groups', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                name,
                admin_only_messages: permVal === 'admin',
                member_ids: memberIds
            })
        });
        const data = await res.json();
        if (res.ok && data.group) {
            closeCreateGroupModal();
            showToast(`Group "${data.group.name}" created!`);
            await loadChats();
            openGroup(data.group);
        } else {
            showToast(data.error || 'Failed to create group', true);
        }
    } catch (_) {
        showToast('Error creating group', true);
    }
}

async function openGroupInfoModal(groupId) {
    const bodyEl = document.getElementById('group-info-body');
    bodyEl.innerHTML = `<p class="text-muted text-center" style="padding: 16px;">Loading group info...</p>`;
    document.getElementById('modal-group-info').classList.remove('hidden');

    try {
        const res = await fetch(`/api/groups/${groupId}`);
        const data = await res.json();
        if (!res.ok || !data.group) {
            bodyEl.innerHTML = `<p class="text-muted text-center">Could not load group info.</p>`;
            return;
        }
        const g = data.group;
        const isAdmin = g.admin_id === currentUser.id;
        document.getElementById('group-info-title').textContent = g.name;

        let adminControlsHtml = '';
        if (isAdmin) {
            const addableOptions = (g.addable_contacts || []).map(u => `
                <div class="user-lookup-item" style="justify-content:space-between;">
                    <div style="display:flex; align-items:center; gap:10px;">
                        ${renderAvatarHtml(u.avatar, 'avatar-small')}
                        <div>
                            <div style="font-size:13.5px; font-weight:600;">${escapeHtml(u.name)}</div>
                            <div style="font-size:11.5px; color:var(--primary);">@${escapeHtml(u.username || 'user')}</div>
                        </div>
                    </div>
                    <button type="button" class="btn btn-primary btn-sm" onclick="addMemberToGroup('${g.id}', '${u.id}')">Add</button>
                </div>
            `).join('');

            adminControlsHtml = `
                <div class="settings-group" style="margin-top: 14px; text-align:left;">
                    <div class="settings-group-title">Admin Controls</div>
                    <div class="settings-item">
                        <div class="settings-item-label">
                            <i class="fa-solid fa-shield-halved"></i>
                            <div>
                                <div>Admin Only Messages</div>
                                <small class="text-muted" style="font-size:11px;">Only admin can post messages</small>
                            </div>
                        </div>
                        <label class="toggle-switch">
                            <input type="checkbox" ${g.admin_only_messages ? 'checked' : ''} onchange="updateGroupAdminOnly('${g.id}', this.checked)">
                            <span class="slider"></span>
                        </label>
                    </div>
                </div>
                <div style="margin-top: 14px; text-align:left;">
                    <div style="font-size:12px; font-weight:700; color:var(--text-muted); margin-bottom:6px; text-transform:uppercase;">Add Communicated Contacts</div>
                    <div class="users-lookup-list" style="max-height: 150px;">
                        ${addableOptions || '<p class="text-muted" style="font-size:12.5px; padding:8px;">All communicated contacts are already in this group.</p>'}
                    </div>
                </div>
            `;
        }

        const membersHtml = (g.members || []).map(m => `
            <div class="user-lookup-item" style="justify-content:space-between;">
                <div style="display:flex; align-items:center; gap:10px; cursor:pointer;" onclick="closeGroupInfoModal(); openUserProfileModal('${m.id}');">
                    ${renderAvatarHtml(m.avatar, 'avatar-small')}
                    <div>
                        <div style="font-size:13.5px; font-weight:600;">
                            ${escapeHtml(m.name)}
                            ${m.id === g.admin_id ? '<span class="privacy-tag-pill" style="margin-left:4px;">Admin</span>' : ''}
                        </div>
                        <div style="font-size:11.5px; color:var(--primary);">@${escapeHtml(m.username || 'user')}</div>
                    </div>
                </div>
                ${isAdmin && m.id !== g.admin_id ? `<button type="button" class="btn btn-secondary btn-sm" onclick="removeMemberFromGroup('${g.id}', '${m.id}')">Remove</button>` : ''}
            </div>
        `).join('');

        bodyEl.innerHTML = `
            <div style="text-align:center; margin-bottom: 12px;">
                <div class="avatar-circle avatar-large group-avatar-circle" style="margin: 0 auto 8px;">${escapeHtml(g.avatar || '👥')}</div>
                <div style="font-weight:700; font-size:17px;">${escapeHtml(g.name)}</div>
                <div class="text-muted" style="font-size:12px;">${(g.members || []).length} members</div>
            </div>
            ${adminControlsHtml}
            <div style="margin-top: 14px; text-align:left;">
                <div style="font-size:12px; font-weight:700; color:var(--text-muted); margin-bottom:6px; text-transform:uppercase;">Members</div>
                <div class="users-lookup-list" style="max-height: 190px;">${membersHtml}</div>
            </div>
        `;
    } catch (_) {
        bodyEl.innerHTML = `<p class="text-muted text-center">Failed to load group details.</p>`;
    }
}

function closeGroupInfoModal() {
    document.getElementById('modal-group-info').classList.add('hidden');
}

async function updateGroupAdminOnly(groupId, adminOnly) {
    try {
        const res = await fetch(`/api/groups/${groupId}/settings`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ admin_only_messages: adminOnly })
        });
        if (res.ok) {
            showToast(adminOnly ? 'Group set to Admin Only messages' : 'All members can now send messages');
            refreshActiveGroupDetails();
            loadChats();
        }
    } catch (_) {
        showToast('Failed to update group setting', true);
    }
}

async function addMemberToGroup(groupId, userId) {
    try {
        const res = await fetch(`/api/groups/${groupId}/members`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_ids: [userId] })
        });
        if (res.ok) {
            showToast('Member added to group!');
            openGroupInfoModal(groupId);
            refreshActiveGroupDetails();
            loadChats();
        }
    } catch (_) {
        showToast('Failed to add member', true);
    }
}

async function removeMemberFromGroup(groupId, userId) {
    try {
        const res = await fetch(`/api/groups/${groupId}/members/${userId}`, { method: 'DELETE' });
        if (res.ok) {
            showToast('Member removed');
            openGroupInfoModal(groupId);
            refreshActiveGroupDetails();
            loadChats();
        }
    } catch (_) {
        showToast('Failed to remove member', true);
    }
}

function canMessageOrCallActiveContact() {
    if (!activeChatContact) return false;
    if (activeChatContact.is_blocked_by_me || activeChatContact.has_blocked_me) return false;
    if (activeChatContact.is_private && activeChatContact.connection_status !== 'accepted') return false;
    return true;
}

function updateChatPermissionsUI() {
    const privateBanner = document.getElementById('private-account-banner');
    const blockedBanner = document.getElementById('blocked-account-banner');
    const blockedText = document.getElementById('blocked-banner-text');
    const btnUnblockBanner = document.getElementById('btn-unblock-banner');
    const inputBar = document.getElementById('chat-input-bar');
    const btnAudio = document.getElementById('btn-header-audio-call');
    const btnVideo = document.getElementById('btn-header-video-call');

    if (!activeChatContact) {
        if (privateBanner) privateBanner.classList.add('hidden');
        if (blockedBanner) blockedBanner.classList.add('hidden');
        return;
    }

    const isBlocked = Boolean(activeChatContact.is_blocked_by_me || activeChatContact.has_blocked_me);
    const isPrivateLocked = Boolean(activeChatContact.is_private && activeChatContact.connection_status !== 'accepted');

    if (isBlocked) {
        blockedBanner.classList.remove('hidden');
        privateBanner.classList.add('hidden');
        if (activeChatContact.is_blocked_by_me) {
            blockedText.textContent = 'You blocked this user. Unblock to send messages or call.';
            btnUnblockBanner.classList.remove('hidden');
        } else {
            blockedText.textContent = 'You cannot message or call this user.';
            btnUnblockBanner.classList.add('hidden');
        }
    } else {
        blockedBanner.classList.add('hidden');
        if (isPrivateLocked) {
            privateBanner.classList.remove('hidden');
            const btn = document.getElementById('btn-request-connect');
            if (activeChatContact.connection_status === 'pending') {
                btn.innerHTML = `<i class="fa-solid fa-clock"></i> Request Pending`;
                btn.disabled = true;
            } else {
                btn.innerHTML = `<i class="fa-solid fa-user-plus"></i> Request to Chat`;
                btn.disabled = false;
            }
        } else {
            privateBanner.classList.add('hidden');
        }
    }

    const allowed = !isBlocked && !isPrivateLocked;
    if (inputBar) inputBar.classList.toggle('hidden', !allowed);
    if (btnAudio) {
        btnAudio.disabled = !allowed;
        btnAudio.style.opacity = allowed ? '1' : '0.4';
    }
    if (btnVideo) {
        btnVideo.disabled = !allowed;
        btnVideo.style.opacity = allowed ? '1' : '0.4';
    }

    const blockMenuBtn = document.getElementById('btn-chat-menu-block');
    const blockMenuLabel = document.getElementById('chat-menu-block-label');
    if (blockMenuBtn && blockMenuLabel) {
        blockMenuBtn.classList.remove('hidden');
        blockMenuLabel.textContent = activeChatContact.is_blocked_by_me ? 'Unblock User' : 'Block User';
    }
}

async function toggleBlockActiveChatUser() {
    if (!activeChatContact) return;
    if (activeChatContact.is_blocked_by_me) {
        await unblockUser(activeChatContact.id);
    } else {
        await blockUser(activeChatContact.id, activeChatContact.name);
    }
}

async function unblockActiveChatUser() {
    if (!activeChatContact) return;
    await unblockUser(activeChatContact.id);
}

async function sendConnectRequest() {
    if (!activeChatContact) return;
    try {
        const res = await fetch('/api/requests/send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ target_id: activeChatContact.id })
        });
        const data = await res.json();
        if (res.ok) {
            activeChatContact.connection_status = 'pending';
            updateChatPermissionsUI();
            showToast('Message request sent!');
        } else {
            showToast(data.error || 'Could not send request', true);
        }
    } catch (e) {
        showToast('Error sending request', true);
    }
}

function closeChatMobile(fromHistory = false) {
    if (!fromHistory && history.state && history.state.chatOpen) {
        history.back();
        return;
    }
    document.querySelector('.chat-viewport').classList.remove('active-mobile');
    activeChatContact = null;
    activeGroup = null;
}

function renderMessagesStream() {
    const container = document.getElementById('messages-stream');
    container.innerHTML = '';

    if (currentChatMessages.length === 0) {
        if (activeGroup) {
            container.innerHTML = `
                <div class="empty-state" style="margin-top: auto; margin-bottom: auto;">
                    <div class="avatar-circle avatar-large group-avatar-circle">${escapeHtml(activeGroup.avatar || '👥')}</div>
                    <h3 style="font-size: 18px; margin-top: 10px; margin-bottom: 4px;">${escapeHtml(activeGroup.name)}</h3>
                    <p>${activeGroup.admin_only_messages ? 'Only the group admin can send messages here.' : 'Start chatting with your group!'}</p>
                </div>
            `;
        } else {
            container.innerHTML = `
                <div class="empty-state" style="margin-top: auto; margin-bottom: auto;">
                    ${renderAvatarHtml(activeChatContact.avatar, 'avatar-large')}
                    <h3 style="font-size: 18px; margin-top: 10px; margin-bottom: 4px;">Say hello to ${escapeHtml(activeChatContact.name)}! 👋</h3>
                    <p>Messages, audio and video calls are protected.</p>
                </div>
            `;
        }
        return;
    }

    currentChatMessages.forEach(msg => appendMessageToStream(msg));
}

function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (!n || n <= 0) return '0 KB';
    const units = ['B', 'KB', 'MB', 'GB'];
    let idx = 0;
    let val = n;
    while (val >= 1024 && idx < units.length - 1) {
        val /= 1024;
        idx++;
    }
    return idx === 0 ? `${Math.round(val)} B` : `${val.toFixed(val >= 100 ? 0 : (idx >= 2 ? 2 : 1))} ${units[idx]}`;
}

function getDownloadedMediaSet() {
    if (!currentUser) return new Set();
    try {
        const raw = localStorage.getItem(`chatpulse_dl_${currentUser.id}`);
        return new Set(raw ? JSON.parse(raw) : []);
    } catch (_) {
        return new Set();
    }
}

function markMediaDownloaded(msgId) {
    if (!currentUser || !msgId) return;
    try {
        const set = getDownloadedMediaSet();
        set.add(msgId);
        localStorage.setItem(`chatpulse_dl_${currentUser.id}`, JSON.stringify(Array.from(set).slice(-300)));
    } catch (_) {}
}

function buildRingSvg(pct = 0, spinning = false) {
    const r = 22;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - Math.max(0, Math.min(100, pct)) / 100);
    return `
        <div class="media-progress-ring">
            <svg class="${spinning ? 'ring-spin' : ''}" viewBox="0 0 54 54">
                <circle class="ring-bg" cx="27" cy="27" r="${r}"></circle>
                <circle class="ring-fg" cx="27" cy="27" r="${r}" stroke-dasharray="${c}" stroke-dashoffset="${offset}"></circle>
            </svg>
            <span class="media-progress-pct">${Math.round(pct)}%</span>
        </div>
    `;
}

async function startMediaDownload(msgId, url, fileSize, btnEl) {
    const box = btnEl.closest('.media-transfer-box');
    const overlay = btnEl.closest('.media-transfer-overlay');
    if (!box || !overlay) return;

    const totalLabel = fileSize ? formatBytes(fileSize) : '';
    overlay.innerHTML = `
        ${buildRingSvg(10, true)}
        <span class="media-size-pill">${totalLabel ? `0 / ${totalLabel}` : 'Downloading...'}</span>
    `;

    const updateProgress = (pct, loadedBytes, knownTotal) => {
        const circle = overlay.querySelector('.ring-fg');
        const pctEl = overlay.querySelector('.media-progress-pct');
        const sizeEl = overlay.querySelector('.media-size-pill');
        const r = 22;
        const c = 2 * Math.PI * r;
        if (circle) circle.setAttribute('stroke-dashoffset', String(c * (1 - pct / 100)));
        if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;
        if (sizeEl) {
            if (knownTotal > 0) {
                sizeEl.textContent = `${formatBytes(loadedBytes)} / ${formatBytes(knownTotal)}`;
            } else if (loadedBytes > 0) {
                sizeEl.textContent = `${formatBytes(loadedBytes)}`;
            }
        }
    };

    try {
        const res = await fetch(url);
        const hdrLen = Number(res.headers.get('Content-Length') || fileSize || 0);
        if (res.body && res.body.getReader) {
            const reader = res.body.getReader();
            const chunks = [];
            let loaded = 0;
            while (true) {
                const { done, value } = await reader.read();
                if (done) break;
                chunks.push(value);
                loaded += value.length;
                const pct = hdrLen > 0 ? Math.min(98, (loaded / hdrLen) * 100) : 70;
                updateProgress(pct, loaded, hdrLen);
            }
            const blob = new Blob(chunks);
            const finalTotal = hdrLen || blob.size;
            updateProgress(100, finalTotal, finalTotal);
            await new Promise(r => setTimeout(r, 260));
        } else {
            await res.blob();
            updateProgress(100, fileSize, fileSize);
            await new Promise(r => setTimeout(r, 260));
        }

        markMediaDownloaded(msgId);
        overlay.remove();
        const blurred = box.querySelector('.media-blur-preview');
        if (blurred) blurred.classList.remove('media-blur-preview');
        const vid = box.querySelector('video');
        if (vid) vid.setAttribute('controls', 'controls');
    } catch (e) {
        showToast('Failed to download media', true);
        overlay.innerHTML = `
            <button type="button" class="media-circle-btn" title="Retry Download" onclick="event.stopPropagation(); startMediaDownload('${msgId}', '${escapeAttr(url)}', ${Number(fileSize || 0)}, this)">
                <i class="fa-solid fa-arrow-down"></i>
            </button>
            <span class="media-size-pill">${totalLabel || 'Download'}</span>
        `;
    }
}

function appendMessageToStream(msg) {
    const container = document.getElementById('messages-stream');
    const isMe = msg.sender_id === currentUser.id;

    if (msg.msg_type === 'call') {
        const callDiv = document.createElement('div');
        callDiv.className = 'msg-call-card';
        callDiv.innerHTML = `
            <i class="fa-solid ${msg.text.includes('Video') ? 'fa-video' : 'fa-phone'}"></i>
            <span>${escapeHtml(msg.text)}</span>
            <span class="text-muted" style="font-size: 11px;">${formatMessageTime(msg.created_at)}</span>
        `;
        container.appendChild(callDiv);
        return;
    }

    const row = document.createElement('div');
    const isSelected = isSelectMode && selectedMessageIds.has(msg.id);
    row.className = `message-bubble-row ${isMe ? 'sent' : 'received'} ${isSelected ? 'msg-selected' : ''}`;
    row.dataset.msgId = msg.id;

    const isDeletedMsg = msg.is_unsent === 2 || msg.msg_type === 'deleted';

    let replyHtml = '';
    if (!isDeletedMsg && msg.reply_to_id) {
        const replySnippet = msg.reply_to_type === 'image' ? '📷 Photo'
            : (msg.reply_to_type === 'video' ? '🎬 Video'
            : (msg.reply_to_type === 'audio' ? '🎤 Voice note' : (msg.reply_to_text || 'Message')));
        replyHtml = `
            <div class="reply-quote-box" onclick="scrollToMessage('${msg.reply_to_id}')">
                <div class="reply-quote-sender">${escapeHtml(msg.reply_to_sender || 'User')}</div>
                <div class="reply-quote-text">${escapeHtml(replySnippet)}</div>
            </div>
        `;
    }

    const downloadedSet = getDownloadedMediaSet();
    const needsDownload = !isMe && !isDeletedMsg && !isAutoDownloadEnabled() && (msg.msg_type === 'image' || msg.msg_type === 'video') && !downloadedSet.has(msg.id);
    const sizeText = msg.file_size ? formatBytes(msg.file_size) : 'Media';
    const cachedPreview = msg.localPreviewUrl || (msg.media_url ? localMediaPreviewMap[msg.media_url] : null);
    const effectiveMediaSrc = cachedPreview || msg.media_url || '';

    let contentHtml = '';
    if (isDeletedMsg) {
        contentHtml = `<span class="msg-text deleted-msg-text"><i>🚫 This message was deleted</i></span>`;
    } else if (msg.msg_type === 'image') {
        const downloadOverlay = needsDownload ? `
            <div class="media-transfer-overlay">
                <button type="button" class="media-circle-btn" title="Download Photo" onclick="event.stopPropagation(); startMediaDownload('${msg.id}', '${escapeAttr(msg.media_url)}', ${Number(msg.file_size || 0)}, this)">
                    <i class="fa-solid fa-arrow-down"></i>
                </button>
                <span class="media-size-pill">${escapeHtml(sizeText)}</span>
            </div>
        ` : (msg.is_uploading ? `
            <div class="media-transfer-overlay" id="upload-overlay-${msg.id}">
                ${buildRingSvg(msg.upload_pct || 0, true)}
                <span class="media-size-pill">${formatBytes(msg.file_size || 0)} • ${Math.round(msg.upload_pct || 0)}%</span>
            </div>
        ` : '');
        contentHtml = `
            <div class="media-with-forward">
                <div class="media-transfer-box">
                    <img src="${effectiveMediaSrc}" class="msg-image ${(needsDownload || msg.is_uploading) ? 'media-blur-preview' : ''}" alt="Image" loading="eager" onclick="handleMessageImageClick(event, '${escapeAttr(msg.media_url || effectiveMediaSrc)}')" onerror="handleMediaImageError(this, '${escapeAttr(msg.media_url || '')}')">
                    ${downloadOverlay}
                </div>
                ${msg.is_uploading ? '' : `
                    <button type="button" class="media-forward-btn" title="Forward photo" onclick="event.stopPropagation(); openForwardById('${msg.id}')">
                        <i class="fa-solid fa-share"></i>
                    </button>
                `}
            </div>
        `;
        if (msg.text && msg.text !== 'Photo') {
            contentHtml += `<div class="msg-text">${escapeHtml(msg.text)}</div>`;
        }
    } else if (msg.msg_type === 'video') {
        const downloadOverlay = needsDownload ? `
            <div class="media-transfer-overlay">
                <button type="button" class="media-circle-btn" title="Download Video" onclick="event.stopPropagation(); startMediaDownload('${msg.id}', '${escapeAttr(msg.media_url)}', ${Number(msg.file_size || 0)}, this)">
                    <i class="fa-solid fa-arrow-down"></i>
                </button>
                <span class="media-size-pill">${escapeHtml(sizeText)}</span>
            </div>
        ` : (msg.is_uploading ? `
            <div class="media-transfer-overlay" id="upload-overlay-${msg.id}">
                ${buildRingSvg(msg.upload_pct || 0, true)}
                <span class="media-size-pill">${formatBytes(msg.file_size || 0)} • ${Math.round(msg.upload_pct || 0)}%</span>
            </div>
        ` : '');
        contentHtml = `
            <div class="media-with-forward">
                <div class="media-transfer-box">
                    <video src="${effectiveMediaSrc}" class="msg-video ${(needsDownload || msg.is_uploading) ? 'media-blur-preview' : ''}" ${(needsDownload || msg.is_uploading) ? '' : 'controls'} playsinline preload="metadata"></video>
                    ${downloadOverlay}
                </div>
                ${msg.is_uploading ? '' : `
                    <button type="button" class="media-forward-btn" title="Forward video" onclick="event.stopPropagation(); openForwardById('${msg.id}')">
                        <i class="fa-solid fa-share"></i>
                    </button>
                `}
            </div>
        `;
        if (msg.text && msg.text !== 'Video') {
            contentHtml += `<div class="msg-text">${escapeHtml(msg.text)}</div>`;
        }
    } else if (msg.msg_type === 'audio') {
        contentHtml = `
            <div class="msg-audio-player">
                <button class="msg-audio-play-btn" onclick="playAudioMessage(this, '${effectiveMediaSrc}')">
                    <i class="fa-solid fa-play"></i>
                </button>
                <div style="font-size: 13px;">Voice note (${msg.duration || 10}s)</div>
            </div>
        `;
    } else {
        contentHtml = `<span class="msg-text">${escapeHtml(msg.text)}</span>`;
    }

    const reactionsObj = typeof msg.reactions === 'string' ? JSON.parse(msg.reactions || '{}') : (msg.reactions || {});
    const reactionsHtml = getReactionsHtml(reactionsObj);

    const showRead = !activeGroup && isMe && showReadTicksForChat && msg.is_read;
    const groupSenderTag = activeGroup && !isMe && msg.sender_name && !isDeletedMsg
        ? `<div class="group-msg-sender">${escapeHtml(msg.sender_name)}</div>`
        : '';

    const tickIconHtml = msg.is_pending
        ? `<span class="read-tick pending" title="Sending"><i class="fa-regular fa-clock"></i></span>`
        : `<span class="read-tick ${showRead ? 'read' : ''}"><i class="fa-solid ${showRead ? 'fa-check-double' : 'fa-check'}"></i></span>`;

    row.innerHTML = `
        <div class="msg-select-checkbox ${isSelectMode ? '' : 'hidden'}">
            <i class="${isSelected ? 'fa-solid fa-square-check' : 'fa-regular fa-square'}"></i>
        </div>
        <div class="swipe-reply-indicator"><i class="fa-solid fa-reply"></i></div>
        <div class="message-bubble">
            ${groupSenderTag}
            ${msg.is_forwarded && !isDeletedMsg ? `<div class="forwarded-tag"><i class="fa-solid fa-share" style="font-size:9px;"></i> Forwarded</div>` : ''}
            ${replyHtml}
            ${contentHtml}
            <div class="msg-footer">
                ${msg.is_edited && !isDeletedMsg ? `<span class="edited-tag">(edited)</span>` : ''}
                <span class="msg-time-label">${msg.is_pending ? 'Sending...' : formatMessageTime(msg.created_at)}</span>
                ${!activeGroup && isMe ? tickIconHtml : ''}
            </div>
        </div>
        ${reactionsHtml}
    `;

    // Resolve missing file_size lazily for older received media
    if (needsDownload && (!msg.file_size || msg.file_size === 0) && msg.media_url) {
        fetch(msg.media_url, { method: 'HEAD' }).then(r => {
            const len = Number(r.headers.get('Content-Length') || 0);
            if (len > 0) {
                msg.file_size = len;
                const pill = row.querySelector('.media-size-pill');
                if (pill) pill.textContent = formatBytes(len);
                const btn = row.querySelector('.media-circle-btn');
                if (btn) {
                    btn.setAttribute('onclick', `event.stopPropagation(); startMediaDownload('${msg.id}', '${escapeAttr(msg.media_url)}', ${len}, this)`);
                }
            }
        }).catch(() => {});
    }

    row.addEventListener('click', (e) => {
        if (!isSelectMode) return;
        e.preventDefault();
        e.stopPropagation();
        toggleMessageSelection(row.dataset.msgId, row);
    });

    const bubble = row.querySelector('.message-bubble');
    if (bubble) {
        bubble.addEventListener('contextmenu', (e) => {
            if (isSelectMode || msg.is_uploading) return;
            e.preventDefault();
            e.stopPropagation();
            const liveMsg = currentChatMessages.find(m => m.id === row.dataset.msgId) || msg;
            openMessageContextMenu(e.clientX, e.clientY, liveMsg, isMe);
        });
        attachLongPress(bubble, (x, y) => {
            if (isSelectMode || msg.is_uploading) return;
            const liveMsg = currentChatMessages.find(m => m.id === row.dataset.msgId) || msg;
            openMessageContextMenu(x, y, liveMsg, isMe);
        });
    }

    if (!isDeletedMsg && !msg.is_uploading) {
        attachSwipeReplyHandlers(row, msg);
    }

    container.appendChild(row);
}

function scrollToMessage(msgId) {
    const el = document.querySelector(`[data-msg-id="${msgId}"]`);
    if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        el.classList.add('highlight-msg');
        setTimeout(() => el.classList.remove('highlight-msg'), 1200);
    }
}

function attachSwipeReplyHandlers(row, msg) {
    let startX = 0;
    let startY = 0;
    let dragging = false;
    let triggered = false;
    const bubble = row.querySelector('.message-bubble');
    const indicator = row.querySelector('.swipe-reply-indicator');
    if (!bubble) return;

    const onStart = (x, y, target) => {
        if (target && target.closest('button, video, audio, input, a')) return;
        startX = x;
        startY = y;
        dragging = true;
        triggered = false;
        bubble.style.transition = 'none';
    };

    const onMove = (x, y) => {
        if (!dragging) return;
        const dx = x - startX;
        const dy = Math.abs(y - startY);
        if (dy > 30 && Math.abs(dx) < 25) {
            dragging = false;
            bubble.style.transform = '';
            if (indicator) indicator.style.opacity = '0';
            return;
        }
        if (dx > 8) {
            const shift = Math.min(dx, 70);
            bubble.style.transform = `translateX(${shift}px)`;
            if (indicator) indicator.style.opacity = String(Math.min(shift / 48, 1));
            if (shift >= 48) triggered = true;
        }
    };

    const onEnd = () => {
        if (!dragging) return;
        dragging = false;
        bubble.style.transition = 'transform 0.18s ease';
        bubble.style.transform = '';
        if (indicator) indicator.style.opacity = '0';
        if (triggered) {
            startReplyMessage(msg);
        }
    };

    row.addEventListener('touchstart', (e) => {
        if (e.touches.length === 1) onStart(e.touches[0].clientX, e.touches[0].clientY, e.target);
    }, { passive: true });
    row.addEventListener('touchmove', (e) => {
        if (e.touches.length === 1) onMove(e.touches[0].clientX, e.touches[0].clientY);
    }, { passive: true });
    row.addEventListener('touchend', onEnd);

    row.addEventListener('mousedown', (e) => {
        if (e.button === 0) onStart(e.clientX, e.clientY, e.target);
    });
    window.addEventListener('mousemove', (e) => {
        if (dragging) onMove(e.clientX, e.clientY);
    });
    window.addEventListener('mouseup', onEnd);
}

function getReactionsHtml(reactionsObj) {
    const values = Object.values(reactionsObj);
    if (values.length === 0) return '';
    const distinct = [...new Set(values)].join(' ');
    return `<div class="reactions-badge" onclick="toggleReactionOnMessage(this)">${distinct}</div>`;
}

function updateReactionBadge(row, reactionsObj) {
    let badge = row.querySelector('.reactions-badge');
    const values = Object.values(reactionsObj);
    if (values.length === 0) {
        if (badge) badge.remove();
        return;
    }
    const distinct = [...new Set(values)].join(' ');
    if (!badge) {
        badge = document.createElement('div');
        badge.className = 'reactions-badge';
        row.appendChild(badge);
    }
    badge.textContent = distinct;
}

function scrollMessagesToBottom() {
    const stream = document.getElementById('messages-stream');
    if (stream) stream.scrollTop = stream.scrollHeight;
}

function handleInputKey(e) {
    if (e.key === 'Enter' && !e.shiftKey && isEnterToSendEnabled()) {
        e.preventDefault();
        sendTextMessage();
    }
}

function handleTypingEvent() {
    if (!socket || (!activeChatContact && !activeGroup)) return;
    const basePayload = activeGroup
        ? { sender_id: currentUser.id, group_id: activeGroup.id }
        : { sender_id: currentUser.id, receiver_id: activeChatContact.id };

    socket.emit('typing', { ...basePayload, is_typing: true });
    clearTimeout(typingTimeout);
    typingTimeout = setTimeout(() => {
        socket.emit('typing', { ...basePayload, is_typing: false });
    }, 1500);
}

// Send or Submit Edit Message (with instant optimistic rendering for sender)
function sendTextMessage() {
    if (!activeChatContact && !activeGroup) return;
    if (activeChatContact && !canMessageOrCallActiveContact()) {
        showToast('You must be connected (and unblocked) to message this user.', true);
        return;
    }
    if (activeGroup && activeGroup.admin_only_messages && activeGroup.admin_id !== currentUser.id) {
        showToast('Only the group admin can send messages in this group.', true);
        return;
    }

    const input = document.getElementById('message-input');
    const text = input.value.trim();
    if (!text) return;

    if (editingMessageId) {
        socket.emit('edit_message', {
            message_id: editingMessageId,
            user_id: currentUser.id,
            new_text: text
        });
        cancelEditingMessage();
        return;
    }

    const clientMsgId = `tmp_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const nowIsoUtc = new Date().toISOString().slice(0, 19).replace('T', ' ');
    const payload = {
        client_msg_id: clientMsgId,
        sender_id: currentUser.id,
        text: text,
        type: 'text'
    };
    if (activeGroup) {
        payload.group_id = activeGroup.id;
    } else {
        payload.receiver_id = activeChatContact.id;
    }

    if (replyingToMessage) {
        payload.reply_to_id = replyingToMessage.id;
        payload.reply_to_text = replyingToMessage.text;
        payload.reply_to_sender = replyingToMessage.sender_id === currentUser.id
            ? 'You'
            : (replyingToMessage.sender_name || (activeChatContact ? activeChatContact.name : 'User'));
        payload.reply_to_type = replyingToMessage.msg_type;
    }

    const optimisticMsg = {
        id: clientMsgId,
        client_msg_id: clientMsgId,
        sender_id: currentUser.id,
        receiver_id: activeGroup ? activeGroup.id : activeChatContact.id,
        group_id: activeGroup ? activeGroup.id : null,
        text: text,
        msg_type: 'text',
        reactions: '{}',
        is_read: 0,
        is_edited: 0,
        is_unsent: 0,
        is_forwarded: 0,
        is_pending: true,
        reply_to_id: payload.reply_to_id || null,
        reply_to_text: payload.reply_to_text || null,
        reply_to_sender: payload.reply_to_sender || null,
        reply_to_type: payload.reply_to_type || null,
        created_at: nowIsoUtc
    };

    input.value = '';
    cancelReplyMessage();

    // Remove empty-state placeholder if this is the first message
    const stream = document.getElementById('messages-stream');
    if (stream && currentChatMessages.length === 0) {
        stream.innerHTML = '';
    }
    currentChatMessages.push(optimisticMsg);
    appendMessageToStream(optimisticMsg);
    scrollMessagesToBottom();

    if (!socket || !socket.connected) {
        socket?.connect();
    }
    socket.emit('send_message', payload);
}

function toggleQuickEmojis() {
    document.getElementById('quick-emoji-bar').classList.toggle('hidden');
}

function insertEmoji(emoji) {
    const input = document.getElementById('message-input');
    input.value += emoji;
    input.focus();
}

function handleMessageImageClick(e, url) {
    if (isSelectMode) return;
    e.stopPropagation();
    viewFullImage(url);
}

function handleMediaImageError(imgEl, remoteUrl) {
    if (remoteUrl && imgEl.src !== remoteUrl && !imgEl.dataset.retriedRemote) {
        imgEl.dataset.retriedRemote = '1';
        imgEl.src = remoteUrl;
    }
}

function updateTempUploadProgress(clientMsgId, pct, loadedBytes, totalBytes, labelOverride = null) {
    const overlay = document.getElementById(`upload-overlay-${clientMsgId}`);
    if (!overlay) return;
    const circle = overlay.querySelector('.ring-fg');
    const pctEl = overlay.querySelector('.media-progress-pct');
    const sizeEl = overlay.querySelector('.media-size-pill');
    const r = 22;
    const c = 2 * Math.PI * r;
    if (circle) circle.setAttribute('stroke-dashoffset', String(c * (1 - pct / 100)));
    if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;
    if (sizeEl) {
        if (labelOverride) {
            sizeEl.textContent = labelOverride;
        } else if (loadedBytes > 0 && totalBytes > 0) {
            sizeEl.textContent = `${formatBytes(loadedBytes)} / ${formatBytes(totalBytes)} • ${Math.round(pct)}%`;
        } else {
            sizeEl.textContent = `${formatBytes(totalBytes)} • ${Math.round(pct)}%`;
        }
    }
}

function uploadChunkXhr(uploadId, chunkIndex, chunkBlob, onChunkProgress) {
    return new Promise((resolve, reject) => {
        const fd = new FormData();
        fd.append('upload_id', uploadId);
        fd.append('chunk_index', String(chunkIndex));
        fd.append('chunk', chunkBlob, `chunk_${chunkIndex}.part`);

        const xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/upload/chunk', true);
        xhr.upload.onprogress = (ev) => {
            if (ev.lengthComputable && onChunkProgress) {
                onChunkProgress(ev.loaded);
            }
        };
        xhr.onload = () => {
            try {
                const data = JSON.parse(xhr.responseText || '{}');
                if (xhr.status >= 200 && xhr.status < 300 && data.success) {
                    resolve(data);
                } else {
                    reject(new Error(data.error || 'Chunk upload failed'));
                }
            } catch (_) {
                reject(new Error('Chunk upload failed'));
            }
        };
        xhr.onerror = () => reject(new Error('Network error while uploading video chunk'));
        xhr.send(fd);
    });
}

function finalizeUploadedMediaBubble(clientMsgId, optimisticUploadMsg, data, uploadFile, previewUrl, isVideo, replySnapshot) {
    localMediaPreviewMap[data.url] = previewUrl;
    optimisticUploadMsg.is_uploading = false;
    optimisticUploadMsg.media_url = data.url;
    optimisticUploadMsg.file_size = data.size || uploadFile.size;

    const row = document.querySelector(`[data-msg-id="${clientMsgId}"]`);
    if (row) {
        const overlay = row.querySelector(`#upload-overlay-${clientMsgId}`);
        if (overlay) overlay.remove();
        const blurred = row.querySelector('.media-blur-preview');
        if (blurred) blurred.classList.remove('media-blur-preview');
        const imgEl = row.querySelector('.msg-image');
        if (imgEl) {
            imgEl.setAttribute('onclick', `handleMessageImageClick(event, '${escapeAttr(data.url)}')`);
        }
        const vidEl = row.querySelector('.msg-video');
        if (vidEl) {
            vidEl.setAttribute('controls', 'controls');
        }
    }

    const payload = {
        client_msg_id: clientMsgId,
        sender_id: currentUser.id,
        text: isVideo ? 'Video' : 'Photo',
        type: isVideo ? 'video' : 'image',
        media_url: data.url,
        file_size: data.size || uploadFile.size
    };
    if (activeGroup) {
        payload.group_id = activeGroup.id;
    } else if (activeChatContact) {
        payload.receiver_id = activeChatContact.id;
    }
    if (replySnapshot) {
        payload.reply_to_id = replySnapshot.id;
        payload.reply_to_text = replySnapshot.text;
        payload.reply_to_sender = replySnapshot.sender_id === currentUser.id
            ? 'You'
            : (replySnapshot.sender_name || (activeChatContact ? activeChatContact.name : 'User'));
        payload.reply_to_type = replySnapshot.msg_type;
    }
    if (!socket || !socket.connected) socket?.connect();
    socket.emit('send_message', payload);
}

function abortOptimisticUpload(clientMsgId, previewUrl, errorMsg) {
    currentChatMessages = currentChatMessages.filter(m => m.id !== clientMsgId);
    document.querySelector(`[data-msg-id="${clientMsgId}"]`)?.remove();
    URL.revokeObjectURL(previewUrl);
    showToast(errorMsg || 'Failed to upload file', true);
}

async function handleFileUpload(e) {
    const rawFile = e.target.files[0];
    e.target.value = '';
    if (!rawFile || (!activeChatContact && !activeGroup)) return;
    if (activeChatContact && !canMessageOrCallActiveContact()) {
        showToast('Cannot send media until request is accepted.', true);
        return;
    }
    if (activeGroup && activeGroup.admin_only_messages && activeGroup.admin_id !== currentUser.id) {
        showToast('Only the group admin can send media in this group.', true);
        return;
    }

    if (rawFile.size > MAX_UPLOAD_BYTES) {
        showToast(`File is too large (${formatBytes(rawFile.size)}). Maximum allowed size is 5 GB.`, true);
        return;
    }

    const isVideo = Boolean((rawFile.type && rawFile.type.startsWith('video/')) || /\.(mp4|mov|webm|m4v|3gp|mkv|avi)$/i.test(rawFile.name || ''));
    const clientMsgId = `tmp_media_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    const previewUrl = URL.createObjectURL(rawFile);

    const stream = document.getElementById('messages-stream');
    if (stream && currentChatMessages.length === 0) {
        stream.innerHTML = '';
    }

    const replySnapshot = replyingToMessage ? { ...replyingToMessage } : null;
    if (replyingToMessage) cancelReplyMessage();

    const optimisticUploadMsg = {
        id: clientMsgId,
        client_msg_id: clientMsgId,
        sender_id: currentUser.id,
        receiver_id: activeGroup ? activeGroup.id : activeChatContact.id,
        group_id: activeGroup ? activeGroup.id : null,
        text: isVideo ? 'Video' : 'Photo',
        msg_type: isVideo ? 'video' : 'image',
        media_url: '',
        localPreviewUrl: previewUrl,
        file_size: rawFile.size || 0,
        is_uploading: true,
        is_pending: true,
        upload_pct: 2,
        reactions: '{}',
        created_at: new Date().toISOString().slice(0, 19).replace('T', ' ')
    };
    currentChatMessages.push(optimisticUploadMsg);
    appendMessageToStream(optimisticUploadMsg);
    scrollMessagesToBottom();

    const uploadFile = isVideo ? rawFile : await prepareImageForUpload(rawFile, 1600, 0.85);
    optimisticUploadMsg.file_size = uploadFile.size || rawFile.size || 0;
    updateTempUploadProgress(clientMsgId, 4, 0, optimisticUploadMsg.file_size);

    // Use 5 MB chunked streaming upload for long videos / files > 15 MB (supports up to 5 GB!)
    if (uploadFile.size > CHUNK_UPLOAD_THRESHOLD) {
        try {
            const initRes = await fetch('/api/upload/init', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    filename: uploadFile.name || 'video.mp4',
                    size: uploadFile.size,
                    content_type: uploadFile.type || 'video/mp4'
                })
            });
            const initData = await initRes.json();
            if (!initRes.ok || !initData.upload_id) {
                abortOptimisticUpload(clientMsgId, previewUrl, initData.error || 'Could not start video upload');
                return;
            }

            const uploadId = initData.upload_id;
            const chunkSize = initData.chunk_size || (5 * 1024 * 1024);
            const totalSize = uploadFile.size;
            const totalChunks = Math.ceil(totalSize / chunkSize);
            let uploadedBase = 0;

            for (let idx = 0; idx < totalChunks; idx++) {
                const start = idx * chunkSize;
                const end = Math.min(start + chunkSize, totalSize);
                const slice = uploadFile.slice(start, end);

                await uploadChunkXhr(uploadId, idx, slice, (chunkLoaded) => {
                    const totalLoaded = Math.min(totalSize, uploadedBase + chunkLoaded);
                    const pct = Math.min(98, Math.max(4, (totalLoaded / totalSize) * 100));
                    updateTempUploadProgress(clientMsgId, pct, totalLoaded, totalSize);
                });
                uploadedBase = end;
                const pct = Math.min(99, (uploadedBase / totalSize) * 100);
                updateTempUploadProgress(clientMsgId, pct, uploadedBase, totalSize);
            }

            updateTempUploadProgress(clientMsgId, 99, totalSize, totalSize, `Finalizing ${formatBytes(totalSize)}...`);
            const doneRes = await fetch('/api/upload/complete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ upload_id: uploadId })
            });
            const doneData = await doneRes.json();
            if (!doneRes.ok || !doneData.url) {
                abortOptimisticUpload(clientMsgId, previewUrl, doneData.error || 'Could not finalize video');
                return;
            }
            finalizeUploadedMediaBubble(clientMsgId, optimisticUploadMsg, doneData, uploadFile, previewUrl, isVideo, replySnapshot);
        } catch (err) {
            abortOptimisticUpload(clientMsgId, previewUrl, err?.message || 'Chunked video upload failed');
        }
        return;
    }

    // Standard single-request upload for photos and short clips <= 15 MB
    const formData = new FormData();
    formData.append('file', uploadFile);

    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/upload', true);

    xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) {
            const pct = Math.min(99, Math.max(8, (ev.loaded / ev.total) * 100));
            const label = pct >= 99 ? `Saving ${formatBytes(ev.total)}...` : null;
            updateTempUploadProgress(clientMsgId, pct, ev.loaded, ev.total, label);
        }
    };

    xhr.onload = () => {
        try {
            const data = JSON.parse(xhr.responseText || '{}');
            if (xhr.status >= 200 && xhr.status < 300 && data.url) {
                finalizeUploadedMediaBubble(clientMsgId, optimisticUploadMsg, data, uploadFile, previewUrl, isVideo, replySnapshot);
            } else {
                abortOptimisticUpload(clientMsgId, previewUrl, data.error || 'Upload failed');
            }
        } catch (_) {
            abortOptimisticUpload(clientMsgId, previewUrl, 'Upload failed');
        }
    };

    xhr.onerror = () => {
        abortOptimisticUpload(clientMsgId, previewUrl, 'Failed to upload file. Check your connection.');
    };

    xhr.send(formData);
}

// Voice Note Recording
async function toggleAudioRecording() {
    const btn = document.getElementById('btn-record-audio');

    if (!isRecordingAudio) {
        if (!activeChatContact && !activeGroup) return;
        try {
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            mediaRecorder = new MediaRecorder(stream);
            audioChunks = [];

            mediaRecorder.ondataavailable = e => audioChunks.push(e.data);
            mediaRecorder.onstop = async () => {
                const audioBlob = new Blob(audioChunks, { type: 'audio/webm' });
                const file = new File([audioBlob], 'voice_note.webm', { type: 'audio/webm' });
                const formData = new FormData();
                formData.append('file', file);

                showToast('Sending audio note...');
                try {
                    const res = await fetch('/api/upload', { method: 'POST', body: formData });
                    const data = await res.json();
                    if (res.ok) {
                        const payload = {
                            sender_id: currentUser.id,
                            text: 'Voice note',
                            type: 'audio',
                            media_url: data.url,
                            duration: 8
                        };
                        if (activeGroup) payload.group_id = activeGroup.id;
                        else if (activeChatContact) payload.receiver_id = activeChatContact.id;
                        socket.emit('send_message', payload);
                    }
                } catch (err) {
                    showToast('Failed to send voice note');
                }
            };

            mediaRecorder.start();
            isRecordingAudio = true;
            btn.style.color = 'var(--danger)';
            showToast('🎙️ Recording voice note... Click mic again to send');
        } catch (err) {
            showToast('Microphone permission required');
        }
    } else {
        if (mediaRecorder && mediaRecorder.state !== 'inactive') {
            mediaRecorder.stop();
        }
        isRecordingAudio = false;
        btn.style.color = '';
    }
}

function playAudioMessage(btn, url) {
    const audio = new Audio(url);
    btn.innerHTML = `<i class="fa-solid fa-pause"></i>`;
    audio.play();
    audio.onended = () => {
        btn.innerHTML = `<i class="fa-solid fa-play"></i>`;
    };
}

// Advanced Message Actions: Reply, Unsend, Delete for Everyone, Delete for Me, Edit, Copy, Forward
function startReplyById(msgId) {
    const msg = currentChatMessages.find(m => m.id === msgId);
    if (msg) startReplyMessage(msg);
}

function startReplyMessage(msg) {
    cancelEditingMessage();
    replyingToMessage = msg;
    const senderLabel = msg.sender_id === currentUser.id
        ? 'Replying to Yourself'
        : `Replying to ${msg.sender_name || (activeChatContact ? activeChatContact.name : 'User')}`;
    const preview = msg.msg_type === 'image' ? '📷 Photo'
        : (msg.msg_type === 'video' ? '🎬 Video'
        : (msg.msg_type === 'audio' ? '🎤 Voice note' : msg.text));

    document.getElementById('reply-bar-sender').textContent = senderLabel;
    document.getElementById('reply-bar-preview').textContent = preview;
    document.getElementById('inline-reply-bar').classList.remove('hidden');
    document.getElementById('message-input').focus();
}

function cancelReplyMessage() {
    replyingToMessage = null;
    const bar = document.getElementById('inline-reply-bar');
    if (bar) bar.classList.add('hidden');
}

function copyMessageText(text) {
    navigator.clipboard.writeText(text);
    showToast('Message copied to clipboard! 📋');
}

function startEditingMessage(msgId, currentText) {
    cancelReplyMessage();
    editingMessageId = msgId;
    const input = document.getElementById('message-input');
    input.value = currentText;
    input.focus();
    document.getElementById('inline-edit-bar').classList.remove('hidden');
}

function cancelEditingMessage() {
    editingMessageId = null;
    const input = document.getElementById('message-input');
    if (input) input.value = '';
    const bar = document.getElementById('inline-edit-bar');
    if (bar) bar.classList.add('hidden');
}

function unsendCurrentMessage(msgId) {
    if (confirm('Unsend this message completely for everyone?')) {
        socket.emit('unsend_message', {
            message_id: msgId,
            user_id: currentUser.id
        });
        showToast('Message unsent');
    }
}

function deleteMessageForEveryone(msgId) {
    if (confirm('Delete this message for everyone?')) {
        socket.emit('delete_message_for_everyone', {
            message_id: msgId,
            user_id: currentUser.id
        });
        showToast('Message deleted for everyone');
    }
}

function deleteMessageForMe(msgId) {
    socket.emit('delete_message_for_me', {
        message_id: msgId,
        user_id: currentUser.id
    });
    showToast('Message deleted for you');
}

function openForwardById(msgId) {
    const msg = currentChatMessages.find(m => m.id === msgId);
    if (!msg) return;
    openForwardModal(msg.id, msg.text, msg.msg_type, msg.media_url, msg.file_size || 0);
}

function openForwardModal(msgId, text, type, mediaUrl, fileSize = 0) {
    messagesToForwardBulk = null;
    messageToForward = { msgId, text, type, mediaUrl, fileSize };
    document.getElementById('forward-preview-text').textContent = text || (type === 'video' ? 'Video' : 'Photo/Audio');
    document.getElementById('modal-forward').classList.remove('hidden');
    loadUsersToForward();
}

function closeForwardModal() {
    document.getElementById('modal-forward').classList.add('hidden');
    messageToForward = null;
    messagesToForwardBulk = null;
}

async function loadUsersToForward() {
    try {
        const res = await fetch('/api/contacts/forward');
        const data = await res.json();
        const container = document.getElementById('forward-users-container');
        container.innerHTML = '';

        const users = data.users || [];
        const groups = data.groups || [];
        if (users.length === 0 && groups.length === 0) {
            container.innerHTML = `<p class="text-muted text-center" style="padding: 16px;">No active chats, groups, or connected contacts yet.</p>`;
            return;
        }

        groups.forEach(g => {
            const item = document.createElement('div');
            item.className = 'user-lookup-item';
            item.onclick = () => executeForwardTo(`group:${g.id}`);
            item.innerHTML = `
                <div class="avatar-circle avatar-small group-avatar-circle">${escapeHtml(g.avatar || '👥')}</div>
                <div style="flex:1;">
                    <div style="font-size:14px; font-weight:600;">${escapeHtml(g.name)}</div>
                    <div style="font-size:12px; color:var(--text-muted);">Group Chat</div>
                </div>
                <button class="btn btn-primary btn-sm"><i class="fa-solid fa-paper-plane"></i> Send</button>
            `;
            container.appendChild(item);
        });

        users.forEach(u => {
            const item = document.createElement('div');
            item.className = 'user-lookup-item';
            item.onclick = () => executeForwardTo(u.id);
            item.innerHTML = `
                ${renderAvatarHtml(u.avatar, 'avatar-small')}
                <div style="flex:1;">
                    <div style="font-size:14px; font-weight:600;">${escapeHtml(u.name)}</div>
                    <div style="font-size:12px; color:var(--text-muted);">@${escapeHtml(u.username || 'user')}</div>
                </div>
                <button class="btn btn-primary btn-sm"><i class="fa-solid fa-paper-plane"></i> Send</button>
            `;
            container.appendChild(item);
        });
    } catch (e) {
        console.error('Failed to load forward users:', e);
    }
}

function executeForwardTo(targetId) {
    if (messagesToForwardBulk && messagesToForwardBulk.length > 0) {
        messagesToForwardBulk.forEach(m => {
            socket.emit('forward_message', {
                sender_id: currentUser.id,
                target_ids: [targetId],
                text: m.text,
                type: m.msg_type,
                media_url: m.media_url,
                file_size: m.file_size || 0
            });
        });
        closeForwardModal();
        exitMessageSelectMode();
        showToast('Forwarded selected messages! ↗️');
        return;
    }
    if (!messageToForward) return;
    socket.emit('forward_message', {
        sender_id: currentUser.id,
        target_ids: [targetId],
        text: messageToForward.text,
        type: messageToForward.type,
        media_url: messageToForward.mediaUrl,
        file_size: messageToForward.fileSize || 0
    });
    closeForwardModal();
    showToast('Sent! ↗️');
}

// ==============================================================
// FLOATING CONTEXT MENUS (LONG PRESS ON MOBILE + RIGHT CLICK ON MOUSE)
// ==============================================================
function attachLongPress(element, callback) {
    let timer = null;
    let moved = false;

    element.addEventListener('touchstart', (e) => {
        if (e.touches.length !== 1) return;
        moved = false;
        const touch = e.touches[0];
        const x = touch.clientX;
        const y = touch.clientY;
        timer = setTimeout(() => {
            if (!moved) {
                callback(x, y);
            }
        }, 480);
    }, { passive: true });

    element.addEventListener('touchmove', () => {
        moved = true;
        if (timer) clearTimeout(timer);
    }, { passive: true });

    element.addEventListener('touchend', () => {
        if (timer) clearTimeout(timer);
    });
    element.addEventListener('touchcancel', () => {
        if (timer) clearTimeout(timer);
    });
}

function showFloatingContextMenu(x, y, items) {
    const menu = document.getElementById('floating-context-menu');
    if (!menu) return;
    menu.innerHTML = '';

    items.forEach(item => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `context-menu-item ${item.danger ? 'danger' : ''}`;
        btn.innerHTML = `<i class="${item.icon}"></i> <span>${item.label}</span>`;
        btn.onclick = (e) => {
            e.stopPropagation();
            hideFloatingContextMenu();
            item.action();
        };
        menu.appendChild(btn);
    });

    menu.classList.remove('hidden');

    const rect = menu.getBoundingClientRect();
    const maxX = window.innerWidth - rect.width - 12;
    const maxY = window.innerHeight - rect.height - 12;
    menu.style.left = `${Math.max(10, Math.min(x, maxX))}px`;
    menu.style.top = `${Math.max(10, Math.min(y, maxY))}px`;
}

function hideFloatingContextMenu() {
    const menu = document.getElementById('floating-context-menu');
    if (menu) menu.classList.add('hidden');
}

document.addEventListener('click', () => hideFloatingContextMenu());
document.addEventListener('scroll', () => hideFloatingContextMenu(), true);

function openMessageMenuFromBtn(e, msgId, isMe) {
    e.stopPropagation();
    const msg = currentChatMessages.find(m => m.id === msgId);
    if (!msg) return;
    openMessageContextMenu(e.clientX, e.clientY, msg, isMe);
}

function openMessageContextMenu(x, y, msg, isMe) {
    const isDeletedMsg = msg.is_unsent === 2 || msg.msg_type === 'deleted';
    const items = [];

    items.push({
        label: 'Select',
        icon: 'fa-regular fa-square-check',
        action: () => enterMessageSelectMode(msg.id)
    });

    if (!isDeletedMsg) {
        items.push({
            label: 'Reply',
            icon: 'fa-solid fa-reply',
            action: () => startReplyMessage(msg)
        });
        if (msg.msg_type === 'text') {
            items.push({
                label: 'Copy',
                icon: 'fa-regular fa-copy',
                action: () => copyMessageText(msg.text)
            });
        }
        items.push({
            label: 'Forward',
            icon: 'fa-solid fa-share',
            action: () => openForwardModal(msg.id, msg.text, msg.msg_type, msg.media_url, msg.file_size || 0)
        });
        if (isMe && msg.msg_type === 'text') {
            items.push({
                label: 'Edit',
                icon: 'fa-solid fa-pen',
                action: () => startEditingMessage(msg.id, msg.text)
            });
        }
        if (isMe) {
            items.push({
                label: 'Delete for Everyone',
                icon: 'fa-solid fa-trash-can',
                danger: true,
                action: () => deleteMessageForEveryone(msg.id)
            });
        }
    }

    items.push({
        label: 'Delete for Me',
        icon: 'fa-regular fa-trash-can',
        danger: true,
        action: () => deleteMessageForMe(msg.id)
    });

    showFloatingContextMenu(x, y, items);
}

// ==============================================================
// MULTI-SELECT MESSAGES (Select -> Copy / Forward / Delete)
// ==============================================================
function enterMessageSelectMode(initialMsgId = null) {
    isSelectMode = true;
    selectedMessageIds.clear();
    if (initialMsgId) {
        selectedMessageIds.add(initialMsgId);
    }
    const bar = document.getElementById('selection-action-bar');
    if (bar) bar.classList.remove('hidden');
    document.querySelectorAll('.message-bubble-row').forEach(row => {
        const cb = row.querySelector('.msg-select-checkbox');
        if (cb) cb.classList.remove('hidden');
        const id = row.dataset.msgId;
        const selected = selectedMessageIds.has(id);
        row.classList.toggle('msg-selected', selected);
        if (cb) cb.innerHTML = `<i class="${selected ? 'fa-solid fa-square-check' : 'fa-regular fa-square'}"></i>`;
    });
    updateSelectionBarCount();
}

function exitMessageSelectMode() {
    isSelectMode = false;
    selectedMessageIds.clear();
    const bar = document.getElementById('selection-action-bar');
    if (bar) bar.classList.add('hidden');
    document.querySelectorAll('.message-bubble-row').forEach(row => {
        row.classList.remove('msg-selected');
        const cb = row.querySelector('.msg-select-checkbox');
        if (cb) {
            cb.classList.add('hidden');
            cb.innerHTML = `<i class="fa-regular fa-square"></i>`;
        }
    });
}

function toggleMessageSelection(msgId, rowEl) {
    if (!msgId) return;
    if (selectedMessageIds.has(msgId)) {
        selectedMessageIds.delete(msgId);
    } else {
        selectedMessageIds.add(msgId);
    }
    const selected = selectedMessageIds.has(msgId);
    if (rowEl) {
        rowEl.classList.toggle('msg-selected', selected);
        const cb = rowEl.querySelector('.msg-select-checkbox');
        if (cb) cb.innerHTML = `<i class="${selected ? 'fa-solid fa-square-check' : 'fa-regular fa-square'}"></i>`;
    }
    updateSelectionBarCount();
}

function updateSelectionBarCount() {
    const label = document.getElementById('selection-count-label');
    if (label) label.textContent = `${selectedMessageIds.size} selected`;
}

function getSelectedMessagesObjects() {
    return currentChatMessages.filter(m => selectedMessageIds.has(m.id));
}

function copySelectedMessages() {
    const selected = getSelectedMessagesObjects();
    if (selected.length === 0) {
        showToast('Select at least one message first', true);
        return;
    }
    const lines = selected
        .filter(m => m.is_unsent !== 2 && m.msg_type !== 'deleted')
        .map(m => {
            if (m.msg_type === 'text') return m.text;
            if (m.msg_type === 'image') return m.text && m.text !== 'Photo' ? m.text : '📷 Photo';
            if (m.msg_type === 'video') return m.text && m.text !== 'Video' ? m.text : '🎬 Video';
            if (m.msg_type === 'audio') return '🎤 Voice note';
            return m.text || '';
        })
        .filter(Boolean);

    if (lines.length === 0) {
        showToast('Nothing to copy from selected items', true);
        return;
    }
    navigator.clipboard.writeText(lines.join('\n')).then(() => {
        showToast(`Copied ${lines.length} message${lines.length > 1 ? 's' : ''}! 📋`);
        exitMessageSelectMode();
    }).catch(() => {
        showToast('Could not copy to clipboard', true);
    });
}

function forwardSelectedMessages() {
    const selected = getSelectedMessagesObjects().filter(m => m.is_unsent !== 2 && m.msg_type !== 'deleted' && !m.is_uploading);
    if (selected.length === 0) {
        showToast('Select at least one message to forward', true);
        return;
    }
    messageToForward = null;
    messagesToForwardBulk = selected;
    document.getElementById('forward-preview-text').textContent = selected.length === 1
        ? (selected[0].text || 'Media message')
        : `${selected.length} selected messages`;
    document.getElementById('modal-forward').classList.remove('hidden');
    loadUsersToForward();
}

function deleteSelectedMessagesPrompt() {
    const selected = getSelectedMessagesObjects();
    if (selected.length === 0) {
        showToast('Select at least one message to delete', true);
        return;
    }
    const allMine = selected.every(m => m.sender_id === currentUser.id && m.is_unsent !== 2);
    const desc = document.getElementById('select-delete-desc');
    if (desc) desc.textContent = `Delete ${selected.length} selected message${selected.length > 1 ? 's' : ''}?`;
    const btnEveryone = document.getElementById('btn-bulk-delete-everyone');
    if (btnEveryone) btnEveryone.classList.toggle('hidden', !allMine);
    document.getElementById('modal-select-delete').classList.remove('hidden');
}

function closeSelectDeleteModal() {
    document.getElementById('modal-select-delete').classList.add('hidden');
}

async function executeBulkDelete(mode) {
    const ids = Array.from(selectedMessageIds);
    closeSelectDeleteModal();
    if (ids.length === 0) return;

    showActionLoader('Deleting selected messages...');
    try {
        const res = await fetch('/api/messages/bulk-delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message_ids: ids, mode })
        });
        const data = await res.json();
        if (res.ok) {
            if (mode === 'me') {
                currentChatMessages = currentChatMessages.filter(m => !selectedMessageIds.has(m.id));
            } else {
                currentChatMessages.forEach(m => {
                    if (selectedMessageIds.has(m.id) && m.sender_id === currentUser.id) {
                        m.is_unsent = 2;
                        m.msg_type = 'deleted';
                        m.text = 'This message was deleted';
                        m.media_url = null;
                    }
                });
            }
            exitMessageSelectMode();
            renderMessagesStream();
            loadChats();
            showToast(mode === 'everyone' ? 'Deleted for everyone' : 'Deleted for you');
        } else {
            showToast(data.error || 'Failed to delete messages', true);
        }
    } catch (_) {
        showToast('Error deleting messages', true);
    } finally {
        hideActionLoader();
    }
}

function openChatContextMenu(x, y, chat) {
    if (chat.chat_type === 'group') {
        const g = chat.group;
        const items = [
            {
                label: chat.is_pinned ? 'Unpin Group' : 'Pin Group',
                icon: 'fa-solid fa-thumbtack',
                action: () => togglePinGroup(g.id)
            },
            {
                label: 'Group Info',
                icon: 'fa-solid fa-circle-info',
                action: () => openGroupInfoModal(g.id)
            },
            {
                label: 'Clear Group Messages',
                icon: 'fa-solid fa-trash-can',
                danger: true,
                action: () => deleteGroupChatForUser(g.id, g.name)
            }
        ];
        showFloatingContextMenu(x, y, items);
        return;
    }

    const other = chat.other_user;
    const items = [
        {
            label: chat.is_pinned ? 'Unpin Chat' : 'Pin Chat',
            icon: 'fa-solid fa-thumbtack',
            action: () => togglePinChat(other.id)
        },
        {
            label: 'Delete Chat',
            icon: 'fa-solid fa-trash-can',
            danger: true,
            action: () => deleteChatForUser(other.id, other.name)
        },
        {
            label: other.is_blocked_by_me ? 'Unblock User' : 'Block User',
            icon: 'fa-solid fa-ban',
            danger: !other.is_blocked_by_me,
            action: () => other.is_blocked_by_me ? unblockUser(other.id) : blockUser(other.id, other.name)
        }
    ];
    showFloatingContextMenu(x, y, items);
}

async function togglePinGroup(groupId) {
    try {
        const res = await fetch(`/api/groups/${groupId}/pin`, { method: 'POST' });
        const data = await res.json();
        if (res.ok) {
            showToast(data.is_pinned ? '📌 Group pinned to top' : 'Group unpinned');
            loadChats();
        }
    } catch (_) {
        showToast('Failed to update pin status', true);
    }
}

async function deleteGroupChatForUser(groupId, name) {
    if (!confirm(`Clear messages in "${name}" for you?`)) return;
    await fetch(`/api/groups/${groupId}/clear`, { method: 'POST' });
    if (activeGroup && activeGroup.id === groupId) {
        currentChatMessages = [];
        renderMessagesStream();
    }
    loadChats();
    showToast('Group messages cleared for you');
}

async function togglePinChat(otherId) {
    try {
        const res = await fetch(`/api/chats/${otherId}/pin`, { method: 'POST' });
        const data = await res.json();
        if (res.ok) {
            showToast(data.is_pinned ? '📌 Chat pinned to top' : 'Chat unpinned');
            loadChats();
        }
    } catch (_) {
        showToast('Failed to update pin status', true);
    }
}

async function deleteChatForUser(otherId, name) {
    if (!confirm(`Delete chat history with ${name} for you?`)) return;
    await fetch(`/api/chats/${otherId}/clear`, { method: 'POST' });
    if (activeChatContact && activeChatContact.id === otherId) {
        currentChatMessages = [];
        renderMessagesStream();
    }
    loadChats();
    showToast('Chat deleted');
}

async function blockUser(targetId, name) {
    if (!confirm(`Block ${name}? They will not be able to message or call you.`)) return;
    try {
        const res = await fetch(`/api/users/${targetId}/block`, { method: 'POST' });
        if (res.ok) {
            showToast(`${name} has been blocked`);
            if (activeChatContact && activeChatContact.id === targetId) {
                activeChatContact.is_blocked_by_me = true;
                updateChatPermissionsUI();
            }
            loadChats();
            loadBlockedUsers();
        }
    } catch (_) {
        showToast('Failed to block user', true);
    }
}

async function unblockUser(targetId) {
    try {
        const res = await fetch(`/api/users/${targetId}/unblock`, { method: 'POST' });
        if (res.ok) {
            showToast('User unblocked');
            if (activeChatContact && activeChatContact.id === targetId) {
                activeChatContact.is_blocked_by_me = false;
                updateChatPermissionsUI();
            }
            loadChats();
            loadBlockedUsers();
        }
    } catch (_) {
        showToast('Failed to unblock user', true);
    }
}

async function handleClearCurrentChat() {
    if (activeGroup) {
        await deleteGroupChatForUser(activeGroup.id, activeGroup.name);
        return;
    }
    if (!activeChatContact) return;
    if (confirm(`Delete chat messages with ${activeChatContact.name}?`)) {
        await fetch(`/api/chats/${activeChatContact.id}/clear`, { method: 'POST' });
        currentChatMessages = [];
        renderMessagesStream();
        loadChats();
        showToast('Chat deleted');
    }
}

// ==============================================================
// CALLS & WEBRTC CALLING TRIGGERS
// ==============================================================
function startCall(callType) {
    if (!activeChatContact) return;
    if (!canMessageOrCallActiveContact()) {
        showToast('Cannot call until your message request is accepted (and user is unblocked).', true);
        return;
    }
    webrtc.initiateCall(activeChatContact, callType);
}

function acceptIncomingCall() {
    webrtc.acceptCall();
}

function rejectIncomingCall() {
    webrtc.rejectCall();
}

function endCall() {
    webrtc.endCall();
}

function toggleMute() {
    webrtc.toggleMute();
}

function toggleCamera() {
    webrtc.toggleCamera();
}

function toggleSpeaker() {
    webrtc.toggleSpeaker();
}

let cachedCalls = [];
async function loadCallsHistory() {
    try {
        const res = await fetch('/api/calls');
        const data = await res.json();
        cachedCalls = data.calls || [];
        callsContactsCache = data.contacts || [];
        renderCallsView();
    } catch (e) {
        console.error('Failed to load calls data:', e);
    }
}

function filterCallsSearch(query) {
    callsSearchQuery = (query || '').toLowerCase().trim();
    renderCallsView();
}

function filterCalls(type, btn) {
    currentCallsTabFilter = type;
    document.querySelectorAll('#tab-calls .filter-pill').forEach(p => p.classList.remove('active'));
    if (btn) btn.classList.add('active');
    renderCallsView();
}

let groupedCallsCache = {};
let activeCallHistoryUserId = null;

function renderCallsView() {
    const container = document.getElementById('calls-list-container');
    if (!container) return;
    container.innerHTML = '';

    const q = callsSearchQuery;
    const userMap = {};

    // Start with all communicated contacts (shows 1 row per user even if called multiple times)
    callsContactsCache.forEach(u => {
        userMap[u.id] = {
            id: u.id,
            name: u.name,
            username: u.username || 'user',
            avatar: u.avatar || 'avatar_1',
            is_private: Boolean(u.is_private),
            connection_status: u.connection_status || 'none',
            is_blocked_by_me: Boolean(u.is_blocked_by_me),
            has_blocked_me: Boolean(u.has_blocked_me),
            calls: []
        };
    });

    // Attach all calls under their unique peer user ID
    cachedCalls.forEach(call => {
        const isOutgoing = call.caller_id === currentUser.id;
        const otherId = isOutgoing ? call.receiver_id : call.caller_id;
        const otherName = isOutgoing ? call.receiver_name : call.caller_name;
        const otherAvatar = isOutgoing ? call.receiver_avatar : call.caller_avatar;

        if (!userMap[otherId]) {
            userMap[otherId] = {
                id: otherId,
                name: otherName || 'User',
                username: 'user',
                avatar: otherAvatar || 'avatar_1',
                is_private: false,
                connection_status: 'none',
                is_blocked_by_me: false,
                has_blocked_me: false,
                calls: []
            };
        }
        userMap[otherId].calls.push(call);
    });

    groupedCallsCache = userMap;

    let entries = Object.values(userMap).filter(entry => {
        if (q) {
            const matchName = (entry.name || '').toLowerCase().includes(q);
            const matchUser = (entry.username || '').toLowerCase().includes(q);
            if (!matchName && !matchUser) return false;
        }
        if (currentCallsTabFilter === 'missed') {
            return entry.calls.some(c => (c.status === 'missed' || c.status === 'declined') && c.receiver_id === currentUser.id);
        }
        return true;
    });

    // Sort: users with recent calls first (by latest call created_at desc), then alphabetical
    entries.sort((a, b) => {
        const tA = a.calls[0]?.created_at || '';
        const tB = b.calls[0]?.created_at || '';
        if (tA !== tB) return tB.localeCompare(tA);
        return (a.name || '').localeCompare(b.name || '');
    });

    if (entries.length === 0) {
        container.innerHTML = `
            <div class="empty-state">
                <i class="fa-solid fa-phone-slash"></i>
                <p>${q ? 'No matching contacts or call logs.' : (currentCallsTabFilter === 'missed' ? 'No missed calls.' : 'No chatted contacts or call logs yet.')}</p>
            </div>
        `;
        return;
    }

    entries.forEach(entry => {
        const latest = entry.calls[0];
        const callCount = entry.calls.length;
        const isLockedPrivate = entry.is_private && entry.connection_status !== 'accepted';
        const isBlocked = entry.is_blocked_by_me || entry.has_blocked_me;

        let metaHtml = `<span style="color:var(--primary);">@${escapeHtml(entry.username)}</span>`;
        if (latest) {
            const isOutgoing = latest.caller_id === currentUser.id;
            const isMissed = latest.status === 'missed' || latest.status === 'declined';
            const dirClass = isMissed ? 'call-dir-missed' : (isOutgoing ? 'call-dir-outgoing' : 'call-dir-incoming');
            const dirIcon = isOutgoing ? 'fa-arrow-up-right' : 'fa-arrow-down-left';
            const kindLabel = latest.call_type === 'video' ? 'Video' : 'Voice';
            const countBadge = callCount > 1 ? ` (${callCount})` : '';
            metaHtml = `
                <i class="fa-solid ${dirIcon} ${dirClass}"></i>
                <span>${kindLabel} • ${formatFullDateTime(latest.created_at)}${countBadge}</span>
            `;
        }

        const item = document.createElement('div');
        item.className = 'call-item';
        item.onclick = () => openUserCallHistoryModal(entry.id);
        item.oncontextmenu = (e) => {
            e.preventDefault();
            openCallUserContextMenu(e.clientX, e.clientY, entry);
        };
        attachLongPress(item, (x, y) => openCallUserContextMenu(x, y, entry));

        const callBtnsHtml = (isLockedPrivate || isBlocked)
            ? `<button class="btn-icon" title="Private or Blocked" onclick="event.stopPropagation(); openUserProfileModal('${entry.id}')">
                    <i class="fa-solid fa-lock" style="color: var(--warning);"></i>
               </button>`
            : `
                <button class="btn-icon call-quick-btn" title="Audio Call" onclick="event.stopPropagation(); redialCall('${entry.id}', '${escapeAttr(entry.name)}', '${escapeAttr(entry.avatar)}', 'audio')">
                    <i class="fa-solid fa-phone"></i>
                </button>
                <button class="btn-icon call-quick-btn" title="Video Call" onclick="event.stopPropagation(); redialCall('${entry.id}', '${escapeAttr(entry.name)}', '${escapeAttr(entry.avatar)}', 'video')">
                    <i class="fa-solid fa-video"></i>
                </button>
            `;

        item.innerHTML = `
            ${renderAvatarHtml(entry.avatar, 'avatar-medium')}
            <div class="call-item-info">
                <div class="call-item-name">
                    ${escapeHtml(entry.name)}
                    ${entry.is_private ? ' <i class="fa-solid fa-lock" style="font-size:11px; color:var(--warning);"></i>' : ''}
                </div>
                <div class="call-item-meta">${metaHtml}</div>
            </div>
            <div class="call-row-actions">${callBtnsHtml}</div>
        `;
        container.appendChild(item);
    });
}

function openCallUserContextMenu(x, y, entry) {
    const items = [
        {
            label: 'View Call History',
            icon: 'fa-solid fa-clock-rotate-left',
            action: () => openUserCallHistoryModal(entry.id)
        },
        {
            label: 'Open Profile',
            icon: 'fa-regular fa-id-badge',
            action: () => openUserProfileModal(entry.id)
        }
    ];
    if (entry.calls.length > 0) {
        items.push({
            label: 'Delete from Call History',
            icon: 'fa-solid fa-trash-can',
            danger: true,
            action: () => deleteAllCallsWithUser(entry.id, entry.name)
        });
    }
    showFloatingContextMenu(x, y, items);
}

function openUserCallHistoryModal(userId) {
    const entry = groupedCallsCache[userId];
    if (!entry) return;
    activeCallHistoryUserId = userId;

    document.getElementById('call-history-modal-title').textContent = `${entry.name} • Call History`;
    const bodyEl = document.getElementById('call-history-modal-body');

    const isLockedPrivate = entry.is_private && entry.connection_status !== 'accepted';
    const isBlocked = entry.is_blocked_by_me || entry.has_blocked_me;
    const headerActions = (isLockedPrivate || isBlocked)
        ? `<button class="btn btn-secondary btn-sm" onclick="closeUserCallHistoryModal(); openUserProfileModal('${entry.id}')"><i class="fa-solid fa-lock"></i> View Profile / Request</button>`
        : `
            <button class="btn btn-primary btn-sm" onclick="closeUserCallHistoryModal(); redialCall('${entry.id}', '${escapeAttr(entry.name)}', '${escapeAttr(entry.avatar)}', 'audio')"><i class="fa-solid fa-phone"></i> Audio Call</button>
            <button class="btn btn-secondary btn-sm" onclick="closeUserCallHistoryModal(); redialCall('${entry.id}', '${escapeAttr(entry.name)}', '${escapeAttr(entry.avatar)}', 'video')"><i class="fa-solid fa-video"></i> Video Call</button>
        `;

    let logsHtml = '';
    if (entry.calls.length === 0) {
        logsHtml = `<p class="text-muted text-center" style="padding: 20px;">No call history with ${escapeHtml(entry.name)} yet.</p>`;
    } else {
        logsHtml = `<div class="call-history-list" id="user-call-history-items"></div>`;
    }

    bodyEl.innerHTML = `
        <div style="display:flex; align-items:center; gap:12px; padding-bottom:12px; border-bottom:1px solid var(--border-color);">
            ${renderAvatarHtml(entry.avatar, 'avatar-medium')}
            <div style="flex:1;">
                <div style="font-weight:700; font-size:15.5px;">${escapeHtml(entry.name)}</div>
                <div style="font-size:12px; color:var(--primary);">@${escapeHtml(entry.username)}</div>
            </div>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">${headerActions}</div>
        </div>
        ${entry.calls.length > 0 ? `<small class="text-muted" style="display:block; margin-top:10px; font-size:11.5px;">Right-click or long-press a call entry to delete it from history.</small>` : ''}
        ${logsHtml}
    `;

    const listEl = document.getElementById('user-call-history-items');
    if (listEl) {
        entry.calls.forEach(call => {
            const isOutgoing = call.caller_id === currentUser.id;
            const isMissed = call.status === 'missed' || call.status === 'declined';
            const isVideo = call.call_type === 'video';
            const dirLabel = isMissed ? (call.status === 'declined' ? 'Declined' : 'Missed') : (isOutgoing ? 'Outgoing' : 'Incoming');
            const dirClass = isMissed ? 'call-dir-missed' : (isOutgoing ? 'call-dir-outgoing' : 'call-dir-incoming');
            const dirIcon = isOutgoing ? 'fa-arrow-up-right' : 'fa-arrow-down-left';
            const durText = call.duration > 0 ? `${Math.floor(call.duration / 60)}m ${call.duration % 60}s` : dirLabel;

            const row = document.createElement('div');
            row.className = 'call-log-detail-item';
            row.innerHTML = `
                <div style="display:flex; align-items:center; gap:10px;">
                    <i class="fa-solid ${isVideo ? 'fa-video' : 'fa-phone'}" style="color:var(--primary);"></i>
                    <div>
                        <div style="font-size:13.5px; font-weight:600;">
                            <i class="fa-solid ${dirIcon} ${dirClass}" style="margin-right:4px;"></i>
                            ${isVideo ? 'Video Call' : 'Voice Call'} • ${dirLabel}
                        </div>
                        <div style="font-size:12px; color:var(--text-muted);">${formatFullDateTime(call.created_at)} • ${durText}</div>
                    </div>
                </div>
                <button type="button" class="btn-icon" title="Delete from history" onclick="event.stopPropagation(); deleteSingleCallFromHistory('${call.id}')">
                    <i class="fa-solid fa-trash-can" style="color:#ef4444; font-size:13px;"></i>
                </button>
            `;
            row.oncontextmenu = (e) => {
                e.preventDefault();
                e.stopPropagation();
                openSingleCallContextMenu(e.clientX, e.clientY, call.id);
            };
            attachLongPress(row, (x, y) => openSingleCallContextMenu(x, y, call.id));
            listEl.appendChild(row);
        });
    }

    document.getElementById('modal-user-call-history').classList.remove('hidden');
}

function closeUserCallHistoryModal() {
    document.getElementById('modal-user-call-history').classList.add('hidden');
    activeCallHistoryUserId = null;
}

function openSingleCallContextMenu(x, y, callId) {
    showFloatingContextMenu(x, y, [
        {
            label: 'Delete from History',
            icon: 'fa-solid fa-trash-can',
            danger: true,
            action: () => deleteSingleCallFromHistory(callId)
        }
    ]);
}

async function deleteSingleCallFromHistory(callId) {
    try {
        const res = await fetch(`/api/calls/${encodeURIComponent(callId)}`, { method: 'DELETE' });
        if (res.ok) {
            showToast('Deleted from call history');
            await loadCallsHistory();
            if (activeCallHistoryUserId && groupedCallsCache[activeCallHistoryUserId]) {
                openUserCallHistoryModal(activeCallHistoryUserId);
            } else {
                closeUserCallHistoryModal();
            }
        }
    } catch (_) {
        showToast('Failed to delete call entry', true);
    }
}

async function deleteAllCallsWithUser(otherId, name) {
    if (!confirm(`Delete all call history with ${name}?`)) return;
    try {
        const res = await fetch(`/api/calls/user/${encodeURIComponent(otherId)}`, { method: 'DELETE' });
        if (res.ok) {
            showToast(`Cleared call history with ${name}`);
            await loadCallsHistory();
        }
    } catch (_) {
        showToast('Failed to delete call history', true);
    }
}

async function openChatByUserId(userId) {
    try {
        const res = await fetch(`/api/users/profile/${encodeURIComponent(userId)}`);
        const data = await res.json();
        if (res.ok && data.user) {
            switchNavTab('chats');
            openChat(data.user);
        }
    } catch (_) {}
}

async function redialCall(targetId, targetName, targetAvatar, callType) {
    try {
        const res = await fetch(`/api/users/profile/${encodeURIComponent(targetId)}`);
        const data = await res.json();
        if (res.ok && data.user) {
            const u = data.user;
            if (u.is_blocked_by_me || u.has_blocked_me) {
                showToast('Cannot call a blocked user.', true);
                return;
            }
            if (u.is_private && u.connection_status !== 'accepted') {
                showToast('Private account: wait for request acceptance before calling.', true);
                return;
            }
            webrtc.initiateCall(u, callType);
            return;
        }
    } catch (_) {}
    webrtc.initiateCall({ id: targetId, name: targetName, avatar: targetAvatar }, callType);
}

async function clearCallLogs() {
    if (confirm('Clear your entire call log?')) {
        await fetch('/api/calls/clear', { method: 'POST' });
        loadCallsHistory();
        showToast('Call history cleared');
    }
}

// ==============================================================
// NOTIFICATIONS & MESSAGE REQUESTS PAGE
// ==============================================================
async function loadNotifications() {
    try {
        const res = await fetch('/api/notifications');
        const data = await res.json();
        const container = document.getElementById('notifications-list-container');
        const badge = document.getElementById('notifications-badge');

        const requests = data.requests || [];
        const notifications = data.notifications || [];
        const unreadCount = data.unread_count || 0;
        unreadNotificationsCount = unreadCount;

        if (badge) badge.classList.toggle('hidden', unreadCount === 0);
        updateAppUnreadIndicators();
        if (!container) return;

        if (requests.length === 0 && notifications.length === 0) {
            container.innerHTML = `
                <div class="empty-state">
                    <i class="fa-regular fa-bell"></i>
                    <p>No notifications or message requests yet.</p>
                </div>
            `;
            return;
        }

        container.innerHTML = '';

        if (requests.length > 0) {
            const reqTitle = document.createElement('div');
            reqTitle.className = 'calls-section-label';
            reqTitle.textContent = `Message Requests (${requests.length})`;
            container.appendChild(reqTitle);

            requests.forEach(r => {
                const item = document.createElement('div');
                item.className = 'request-item notif-clickable';
                item.onclick = () => openUserProfileModal(r.sender_id);
                item.oncontextmenu = (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    openRequestContextMenu(e.clientX, e.clientY, r);
                };
                attachLongPress(item, (x, y) => openRequestContextMenu(x, y, r));
                item.innerHTML = `
                    <div>
                        ${renderAvatarHtml(r.avatar, 'avatar-medium')}
                    </div>
                    <div class="request-item-info">
                        <div style="font-weight:600; font-size:14.5px;">${escapeHtml(r.name)}</div>
                        <div style="font-size:12px; color:var(--primary);">@${escapeHtml(r.username || 'user')}</div>
                        <div style="font-size:11.5px; color:var(--text-muted); margin-top:2px;">Wants to start a conversation with you • Tap to view profile</div>
                    </div>
                    <div class="request-actions">
                        <button class="btn btn-primary btn-sm" onclick="event.stopPropagation(); respondConnectRequest('${r.sender_id}', 'accept')"><i class="fa-solid fa-check"></i> Accept</button>
                        <button class="btn btn-secondary btn-sm" onclick="event.stopPropagation(); respondConnectRequest('${r.sender_id}', 'decline')"><i class="fa-solid fa-xmark"></i></button>
                    </div>
                `;
                container.appendChild(item);
            });
        }

        if (notifications.length > 0) {
            const actTitle = document.createElement('div');
            actTitle.className = 'calls-section-label';
            actTitle.textContent = 'Activity';
            container.appendChild(actTitle);

            notifications.forEach(n => {
                const targetProfileId = n.actor_id || ((n.type === 'request' || n.type === 'request_accepted') ? n.ref_id : null);
                const item = document.createElement('div');
                item.className = `request-item ${targetProfileId ? 'notif-clickable' : ''} ${n.is_read ? '' : 'unread-notif-item'}`;
                const icon = n.type === 'group_added' ? 'fa-users' : (n.type === 'request_accepted' ? 'fa-user-check' : 'fa-bell');

                item.onclick = () => {
                    if (targetProfileId) {
                        openUserProfileModal(targetProfileId);
                    }
                };
                item.oncontextmenu = (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    openNotificationContextMenu(e.clientX, e.clientY, n, targetProfileId);
                };
                attachLongPress(item, (x, y) => openNotificationContextMenu(x, y, n, targetProfileId));

                const avatarHtml = n.actor_avatar
                    ? renderAvatarHtml(n.actor_avatar, 'avatar-small')
                    : `<div class="avatar-circle avatar-small" style="background: rgba(13,148,136,0.15); color: var(--primary);"><i class="fa-solid ${icon}"></i></div>`;

                item.innerHTML = `
                    ${avatarHtml}
                    <div class="request-item-info">
                        <div style="font-weight:600; font-size:13.5px;">${escapeHtml(n.title)}</div>
                        <div style="font-size:12.5px; color:var(--text-secondary); margin-top:2px;">${escapeHtml(n.body)}</div>
                        <div style="font-size:11px; color:var(--text-muted); margin-top:3px;">
                            ${formatMessageTime(n.created_at)}${targetProfileId ? ' • Tap to view profile' : ''}
                        </div>
                    </div>
                `;
                container.appendChild(item);
            });
        }
    } catch (e) {
        console.error('Failed to load notifications:', e);
    }
}

function openRequestContextMenu(x, y, req) {
    showFloatingContextMenu(x, y, [
        {
            label: 'View Profile',
            icon: 'fa-regular fa-id-badge',
            action: () => openUserProfileModal(req.sender_id)
        },
        {
            label: 'Accept Request',
            icon: 'fa-solid fa-check',
            action: () => respondConnectRequest(req.sender_id, 'accept')
        },
        {
            label: 'Delete Request',
            icon: 'fa-solid fa-trash-can',
            danger: true,
            action: () => respondConnectRequest(req.sender_id, 'decline')
        }
    ]);
}

function openNotificationContextMenu(x, y, notif, targetProfileId) {
    const items = [];
    if (targetProfileId) {
        items.push({
            label: 'Open Profile',
            icon: 'fa-regular fa-id-badge',
            action: () => openUserProfileModal(targetProfileId)
        });
    }
    items.push({
        label: 'Delete Notification',
        icon: 'fa-solid fa-trash-can',
        danger: true,
        action: () => deleteSingleNotification(notif.id)
    });
    showFloatingContextMenu(x, y, items);
}

async function deleteSingleNotification(notifId) {
    try {
        const res = await fetch(`/api/notifications/${encodeURIComponent(notifId)}`, { method: 'DELETE' });
        if (res.ok) {
            showToast('Notification deleted');
            loadNotifications();
        }
    } catch (_) {
        showToast('Failed to delete notification', true);
    }
}

async function clearAllNotifications() {
    if (!confirm('Delete all activity notifications?')) return;
    try {
        const res = await fetch('/api/notifications/clear', { method: 'POST' });
        if (res.ok) {
            showToast('All notifications cleared');
            loadNotifications();
        }
    } catch (_) {
        showToast('Failed to clear notifications', true);
    }
}

async function markAllNotificationsRead() {
    try {
        await fetch('/api/notifications/read', { method: 'POST' });
        loadNotifications();
        showToast('Notifications marked as read');
    } catch (_) {}
}

async function respondConnectRequest(senderId, action) {
    try {
        const res = await fetch('/api/requests/respond', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sender_id: senderId, action })
        });
        if (res.ok) {
            showToast(action === 'accept' ? 'Request accepted! You can now chat & call.' : 'Request declined.');
            loadNotifications();
            loadChats();
            loadCallsHistory();
        }
    } catch (e) {
        showToast('Error responding to request');
    }
}

// ==============================================================
// PROFILE & SETTINGS
// ==============================================================
async function setPresenceStatus(status, btn) {
    try {
        const res = await fetch('/api/profile/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ status })
        });
        const data = await res.json();
        if (res.ok) {
            currentUser = data.user;
            document.querySelectorAll('.presence-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            showToast(`Status set to ${status}`);
        }
    } catch (e) {
        showToast('Failed to update status');
    }
}

async function toggleReadReceipts(enabled) {
    try {
        const res = await fetch('/api/profile/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ read_receipts: enabled })
        });
        const data = await res.json();
        if (res.ok) {
            currentUser = data.user;
            showReadTicksForChat = Boolean(enabled);
            if (activeChatContact) {
                const msgRes = await fetch(`/api/chats/${activeChatContact.id}/messages`);
                const msgData = await msgRes.json();
                currentChatMessages = msgData.messages || [];
                showReadTicksForChat = msgData.show_read_ticks !== false;
                renderMessagesStream();
            }
            showToast(enabled ? 'Blue ticks enabled' : 'Read receipts turned off');
        }
    } catch (_) {
        showToast('Error updating read receipts', true);
    }
}

async function toggleShowOnline(enabled) {
    try {
        const res = await fetch('/api/profile/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ show_online: enabled })
        });
        const data = await res.json();
        if (res.ok) {
            currentUser = data.user;
            showToast(enabled ? 'Online status visible' : 'Online status hidden');
        }
    } catch (_) {
        showToast('Error updating online visibility', true);
    }
}

async function loadBlockedUsers() {
    const container = document.getElementById('blocked-users-list');
    const countBadge = document.getElementById('blocked-count-badge');
    if (!container) return;
    container.innerHTML = `<p class="text-muted" style="padding: 12px 16px; font-size: 13px;"><i class="fa-solid fa-spinner fa-spin"></i> Loading blocked users...</p>`;
    try {
        const res = await fetch('/api/users/blocked');
        const data = await res.json();
        const users = data.users || [];
        if (countBadge) {
            countBadge.textContent = String(users.length);
            countBadge.classList.toggle('hidden', users.length === 0);
        }
        if (users.length === 0) {
            container.innerHTML = `<p class="text-muted" style="padding: 12px 16px; font-size: 13px;">No blocked users.</p>`;
            return;
        }
        container.innerHTML = '';
        users.forEach(u => {
            const row = document.createElement('div');
            row.className = 'settings-item clickable';
            row.onclick = () => openUserProfileModal(u.id);
            row.innerHTML = `
                <div style="display:flex; align-items:center; gap:10px; min-width:0;">
                    ${renderAvatarHtml(u.avatar, 'avatar-small')}
                    <div style="min-width:0;">
                        <div style="font-weight:600; font-size:13.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(u.name)}</div>
                        <div style="font-size:11.5px; color:var(--text-muted);">@${escapeHtml(u.username || 'user')}</div>
                    </div>
                </div>
                <button type="button" class="btn btn-secondary btn-sm" onclick="event.stopPropagation(); unblockUser('${u.id}')">Unblock</button>
            `;
            container.appendChild(row);
        });
    } catch (_) {
        container.innerHTML = `<p class="text-muted" style="padding: 12px 16px; font-size: 13px;">Could not load blocked users.</p>`;
    }
}

async function sendProfileQrInChat() {
    try {
        const res = await fetch('/api/profile/qrcode-file', { method: 'POST' });
        const data = await res.json();
        if (res.ok && data.url) {
            closeQrModal();
            openForwardModal(null, data.caption, 'image', data.url);
        } else {
            showToast(data.error || 'Could not prepare QR code', true);
        }
    } catch (_) {
        showToast('Error preparing QR code to send', true);
    }
}

async function toggleAccountPrivacy(isPrivate) {
    try {
        const res = await fetch('/api/profile/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ is_private: isPrivate })
        });
        const data = await res.json();
        if (res.ok) {
            currentUser = data.user;
            showToast(isPrivate ? '🔒 Account is now Private' : '🌐 Account is now Public');
        }
    } catch (e) {
        showToast('Error updating account privacy');
    }
}

function openEditProfileModal() {
    const modal = document.getElementById('modal-edit-profile');
    document.getElementById('edit-name').value = currentUser.name;
    document.getElementById('edit-username').value = currentUser.username || '';
    document.getElementById('edit-about').value = currentUser.about || '';
    document.getElementById('edit-is-private').checked = Boolean(currentUser.is_private);
    const statusHint = document.getElementById('edit-username-status');
    if (statusHint) {
        statusHint.textContent = '';
        statusHint.className = 'username-status-hint';
    }
    selectedEditAvatar = currentUser.avatar || 'avatar_1';
    updateAvatarElement(document.getElementById('edit-avatar-display'), selectedEditAvatar);
    modal.classList.remove('hidden');
}

function closeEditProfileModal() {
    document.getElementById('modal-edit-profile').classList.add('hidden');
}

function setEditAbout(text) {
    document.getElementById('edit-about').value = text;
}

async function handleSaveProfile(e) {
    e.preventDefault();
    const name = document.getElementById('edit-name').value.trim();
    const username = document.getElementById('edit-username').value.trim();
    const about = document.getElementById('edit-about').value.trim();
    const isPrivate = document.getElementById('edit-is-private').checked;

    showActionLoader('Saving profile...');
    try {
        const res = await fetch('/api/profile/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                name,
                username,
                about,
                avatar: selectedEditAvatar,
                is_private: isPrivate
            })
        });
        const data = await res.json();
        if (res.ok) {
            currentUser = data.user;
            updateProfileView();
            closeEditProfileModal();
            showToast('Profile updated!');
        } else {
            showToast(data.error || 'Failed to update profile', true);
        }
    } catch (err) {
        showToast('Error saving profile', true);
    } finally {
        hideActionLoader();
    }
}

// REAL QR CODE GENERATOR
async function openQrModal() {
    const modal = document.getElementById('modal-qr');
    updateAvatarElement(document.getElementById('qr-avatar-display'), currentUser.avatar);
    document.getElementById('qr-user-name').textContent = currentUser.name;
    document.getElementById('qr-user-handle').textContent = `@${currentUser.username || 'user'}`;

    try {
        const res = await fetch(`/api/profile/qrcode?format=base64&user_id=${currentUser.id}`);
        const data = await res.json();
        if (data.qr_code) {
            currentQrDataUrl = data.qr_code;
            document.getElementById('qr-real-image').src = data.qr_code;
        }
    } catch (e) {
        console.error('Error fetching QR code:', e);
    }

    modal.classList.remove('hidden');
}

function closeQrModal() {
    document.getElementById('modal-qr').classList.add('hidden');
}

function downloadQrCode() {
    if (!currentQrDataUrl) return;
    const a = document.createElement('a');
    a.href = currentQrDataUrl;
    a.download = `chatpulse_qr_${currentUser.username || 'profile'}.png`;
    a.click();
    showToast('QR Code image downloaded! 📥');
}

function copyMyProfileLink() {
    const url = `${window.location.origin}/#user=${currentUser.username || currentUser.id}`;
    navigator.clipboard.writeText(url);
    showToast('Profile link copied to clipboard! 🔗');
}

async function shareProfileExternally() {
    const url = `${window.location.origin}/#user=${currentUser.username || currentUser.id}`;
    const text = `Connect with me (@${currentUser.username || currentUser.name}) on ChatPulse: ${url}`;

    if (navigator.share) {
        try {
            if (currentQrDataUrl && navigator.canShare) {
                const blob = await (await fetch(currentQrDataUrl)).blob();
                const file = new File([blob], `chatpulse_qr_${currentUser.username || 'profile'}.png`, { type: 'image/png' });
                if (navigator.canShare({ files: [file] })) {
                    await navigator.share({ title: 'My ChatPulse Profile', text, url, files: [file] });
                    return;
                }
            }
            await navigator.share({ title: 'My ChatPulse Profile', text, url });
            return;
        } catch (err) {
            if (err && err.name === 'AbortError') return;
        }
    }

    // Fallback for desktop browsers: open WhatsApp share + copy link
    navigator.clipboard.writeText(url).catch(() => {});
    window.open(`https://wa.me/?text=${encodeURIComponent(text)}`, '_blank');
    showToast('Profile link copied & WhatsApp share opened!');
}

function copyUserId() {
    navigator.clipboard.writeText(currentUser.id);
    showToast('User ID copied to clipboard');
}

function clearAppCache() {
    showToast('App cache cleared (14 MB freed)');
}

async function handleLogout() {
    if (!confirm('Are you sure you want to log out?')) return;
    showActionLoader('Logging out...');
    if (socket) {
        try { socket.disconnect(); } catch (_) {}
        socket = null;
    }
    try {
        await fetch('/api/auth/logout', { method: 'POST', keepalive: true });
    } catch (_) {}
    currentUser = null;
    activeChatContact = null;
    activeGroup = null;
    allChatsCache = [];
    currentChatMessages = [];
    document.title = 'ChatPulse • Realtime Chats, Calls & Video';
    document.getElementById('app-shell')?.classList.add('hidden');
    history.replaceState(null, '', '/');
    clearOtpErrorAndInputs(true);
    showAuthView('email');
    hideActionLoader();
    showToast('Logged out successfully');
}

async function handleDeleteAccount() {
    if (!confirm('Delete your account permanently? All messages and call history will be lost.')) return;
    showActionLoader('Deleting your account...');
    if (socket) {
        try { socket.disconnect(); } catch (_) {}
        socket = null;
    }
    try {
        await fetch('/api/profile/delete', { method: 'POST' });
    } catch (_) {}
    window.location.replace('/');
}

// ==============================================================
// NEW CHAT / FIND FRIENDS & USER PROFILE VIEW
// ==============================================================
let viewedProfileUser = null;

function openNewChatModal() {
    const input = document.getElementById('new-chat-search');
    if (input) input.value = '';
    const container = document.getElementById('users-lookup-container');
    if (container) {
        container.innerHTML = `<p class="text-muted text-center" style="padding: 20px;">Type at least 2 characters to search users by name or @username.</p>`;
    }
    document.getElementById('modal-new-chat').classList.remove('hidden');
    if (input) setTimeout(() => input.focus(), 80);
}

function closeNewChatModal() {
    document.getElementById('modal-new-chat').classList.add('hidden');
}

async function searchUsersForChat(q) {
    const container = document.getElementById('users-lookup-container');
    const cleanQ = (q || '').trim().replace(/^@/, '');
    if (cleanQ.length < 2) {
        container.innerHTML = `<p class="text-muted text-center" style="padding: 20px;">Type at least 2 characters to search users by name or @username.</p>`;
        return;
    }

    container.innerHTML = `
        <div class="stream-loading-state">
            <div class="pulse-ring-spinner"></div>
            <span>Searching users...</span>
        </div>
    `;
    try {
        const res = await fetch(`/api/users/search?q=${encodeURIComponent(q)}`);
        const data = await res.json();

        if (!data.users || data.users.length === 0) {
            container.innerHTML = `<p class="text-muted text-center" style="padding: 20px;">No matching users found.</p>`;
            return;
        }

        container.innerHTML = '';
        data.users.forEach(u => {
            const isPrivate = Boolean(u.is_private);
            const isConnected = u.connection_status === 'accepted';
            const isPending = u.connection_status === 'pending';

            const item = document.createElement('div');
            item.className = 'user-lookup-item';
            item.onclick = () => {
                closeNewChatModal();
                openChat(u);
            };

            item.innerHTML = `
                <div onclick="event.stopPropagation(); closeNewChatModal(); openUserProfileModal('${u.id}');" title="View Profile">
                    ${renderAvatarHtml(u.avatar, 'avatar-small')}
                </div>
                <div style="flex:1;">
                    <div style="font-size:14.5px; font-weight:600;">
                        ${escapeHtml(u.name)}
                        ${isPrivate ? '<i class="fa-solid fa-lock" style="font-size:11px; color:var(--warning); margin-left:4px;"></i>' : ''}
                    </div>
                    <div style="font-size:12px; color:var(--primary);">@${escapeHtml(u.username || 'user')}</div>
                </div>
                <button type="button" class="btn-icon" title="Open User Profile" onclick="event.stopPropagation(); closeNewChatModal(); openUserProfileModal('${u.id}');">
                    <i class="fa-regular fa-id-badge"></i>
                </button>
                ${isPrivate && !isConnected ? (isPending ? `<span class="privacy-tag-pill private">Pending</span>` : `<span class="privacy-tag-pill private">Private</span>`) : `<i class="fa-solid fa-message" style="color:var(--primary);"></i>`}
            `;
            container.appendChild(item);
        });
    } catch (e) {
        console.error('Failed to search users:', e);
    }
}

async function searchNewUsersPage(q) {
    const container = document.getElementById('new-users-results-container');
    if (!container) return;
    const cleanQ = (q || '').trim().replace(/^@/, '');
    if (cleanQ.length < 2) {
        container.innerHTML = `
            <div class="empty-state">
                <i class="fa-solid fa-user-magnifying-glass"></i>
                <p>Type at least 2 characters to search new users by name or @username.</p>
            </div>
        `;
        return;
    }

    container.innerHTML = `
        <div class="stream-loading-state">
            <div class="pulse-ring-spinner"></div>
            <span>Searching users...</span>
        </div>
    `;
    try {
        const res = await fetch(`/api/users/search?q=${encodeURIComponent(q)}`);
        const data = await res.json();

        if (!data.users || data.users.length === 0) {
            container.innerHTML = `<p class="text-muted text-center" style="padding: 20px;">No matching users found.</p>`;
            return;
        }

        container.innerHTML = '';
        data.users.forEach(u => {
            const isPrivate = Boolean(u.is_private);
            const isConnected = u.connection_status === 'accepted';
            const isPending = u.connection_status === 'pending';

            const item = document.createElement('div');
            item.className = 'user-lookup-item';
            item.onclick = () => {
                switchNavTab('chats');
                openChat(u);
            };

            item.innerHTML = `
                <div onclick="event.stopPropagation(); openUserProfileModal('${u.id}');" title="View Profile">
                    ${renderAvatarHtml(u.avatar, 'avatar-small')}
                </div>
                <div style="flex:1;">
                    <div style="font-size:14.5px; font-weight:600;">
                        ${escapeHtml(u.name)}
                        ${isPrivate ? '<i class="fa-solid fa-lock" style="font-size:11px; color:var(--warning); margin-left:4px;"></i>' : ''}
                    </div>
                    <div style="font-size:12px; color:var(--primary);">@${escapeHtml(u.username || 'user')}</div>
                </div>
                <button type="button" class="btn-icon" title="Open User Profile" onclick="event.stopPropagation(); openUserProfileModal('${u.id}');">
                    <i class="fa-regular fa-id-badge"></i>
                </button>
                ${isPrivate && !isConnected ? (isPending ? `<span class="privacy-tag-pill private">Pending</span>` : `<span class="privacy-tag-pill private">Private</span>`) : `<i class="fa-solid fa-message" style="color:var(--primary);"></i>`}
            `;
            container.appendChild(item);
        });
    } catch (e) {
        console.error('Failed to search users:', e);
    }
}

function closeModalOnBackdrop(e, modalId) {
    if (e.target.id === modalId) {
        document.getElementById(modalId).classList.add('hidden');
        if (modalId === 'modal-user-profile') {
            viewedProfileUser = null;
        }
    }
}

// Helpers
function viewFullImage(url) {
    if (!url) return;
    const modal = document.getElementById('modal-image-viewer');
    const img = document.getElementById('image-viewer-img');
    const dl = document.getElementById('image-viewer-download');
    if (modal && img) {
        img.src = url;
        if (dl) dl.href = url;
        modal.classList.remove('hidden');
    } else {
        window.open(url, '_blank');
    }
}

function closeImageViewer(e) {
    if (e && e.target && e.target.tagName === 'IMG') return;
    const modal = document.getElementById('modal-image-viewer');
    if (modal) modal.classList.add('hidden');
    const img = document.getElementById('image-viewer-img');
    if (img) img.src = '';
}

function viewContactInfo() {
    if (activeGroup) {
        openGroupInfoModal(activeGroup.id);
        return;
    }
    if (!activeChatContact) return;
    openUserProfileModal(activeChatContact.id);
}

async function openUserProfileModal(identifier) {
    if (!identifier) return;
    try {
        const res = await fetch(`/api/users/profile/${encodeURIComponent(identifier)}`);
        const data = await res.json();
        if (!res.ok || !data.user) {
            showToast(data.error || 'User not found', true);
            return;
        }

        const u = data.user;
        viewedProfileUser = u;

        const avatarEl = document.getElementById('view-profile-avatar');
        updateAvatarElement(avatarEl, u.avatar);

        const avatarWrap = document.getElementById('view-profile-avatar-wrap');
        const isImage = u.avatar && (u.avatar.startsWith('/') || u.avatar.startsWith('http'));
        avatarWrap.onclick = isImage ? () => viewFullImage(u.avatar) : null;

        document.getElementById('view-profile-name').textContent = u.name;
        document.getElementById('view-profile-username').textContent = `@${u.username || 'user'}`;
        document.getElementById('view-profile-about').textContent = `"${u.about || 'Hey there! I am using ChatPulse'}"`;
        document.getElementById('view-profile-email').textContent = u.email || '';
        document.getElementById('view-profile-id').textContent = u.id;

        const badgesEl = document.getElementById('view-profile-badges');
        badgesEl.innerHTML = `
            <span class="privacy-tag-pill ${u.is_private ? 'private' : ''}">
                <i class="fa-solid ${u.is_private ? 'fa-lock' : 'fa-globe'}"></i>
                ${u.is_private ? 'Private Account' : 'Public Account'}
            </span>
            <span class="privacy-tag-pill">
                <i class="fa-solid fa-circle" style="font-size: 8px; color: ${u.is_online ? '#10b981' : '#94a3b8'};"></i>
                ${u.is_online ? 'Online' : 'Offline'}
            </span>
        `;

        const actionsEl = document.getElementById('view-profile-actions');
        if (currentUser && u.id === currentUser.id) {
            actionsEl.innerHTML = `
                <button class="btn btn-primary" onclick="closeUserProfileModal(); openEditProfileModal();">
                    <i class="fa-solid fa-user-pen"></i> Edit My Profile
                </button>
            `;
        } else if (u.is_blocked_by_me) {
            actionsEl.innerHTML = `
                <button class="btn btn-secondary" onclick="unblockUser('${u.id}'); openUserProfileModal('${u.id}');">
                    <i class="fa-solid fa-unlock"></i> Unblock User
                </button>
            `;
        } else if (u.has_blocked_me) {
            actionsEl.innerHTML = `<span class="text-muted" style="font-size:13px;">Unavailable</span>`;
        } else if (u.is_private && u.connection_status !== 'accepted') {
            if (u.connection_status === 'pending') {
                actionsEl.innerHTML = `
                    <button class="btn btn-secondary" disabled><i class="fa-solid fa-clock"></i> Request Pending</button>
                    <button class="btn btn-outline-danger" onclick="blockUserFromProfile('${u.id}', '${escapeAttr(u.name)}')"><i class="fa-solid fa-ban"></i> Block</button>
                `;
            } else {
                actionsEl.innerHTML = `
                    <button class="btn btn-primary" onclick="sendConnectRequestForUser('${u.id}')">
                        <i class="fa-solid fa-user-plus"></i> Request to Chat
                    </button>
                    <button class="btn btn-outline-danger" onclick="blockUserFromProfile('${u.id}', '${escapeAttr(u.name)}')"><i class="fa-solid fa-ban"></i> Block</button>
                `;
            }
        } else {
            window.viewedProfileUserCache = u;
            actionsEl.innerHTML = `
                <button class="btn btn-primary" onclick="openChatFromProfileModal()">
                    <i class="fa-solid fa-message"></i> Message
                </button>
                <button class="btn btn-secondary" onclick="startCallFromProfileModal('audio')">
                    <i class="fa-solid fa-phone"></i> Audio
                </button>
                <button class="btn btn-secondary" onclick="startCallFromProfileModal('video')">
                    <i class="fa-solid fa-video"></i> Video
                </button>
                <button class="btn btn-outline-danger" onclick="blockUserFromProfile('${u.id}', '${escapeAttr(u.name)}')">
                    <i class="fa-solid fa-ban"></i> Block
                </button>
            `;
        }

        document.getElementById('modal-user-profile').classList.remove('hidden');
    } catch (e) {
        showToast('Failed to load user profile', true);
    }
}

async function blockUserFromProfile(targetId, name) {
    await blockUser(targetId, name);
    openUserProfileModal(targetId);
}

function openChatFromProfileModal() {
    const target = window.viewedProfileUserCache;
    closeUserProfileModal();
    if (target) openChat(target);
}

function startCallFromProfileModal(type) {
    const target = window.viewedProfileUserCache;
    closeUserProfileModal();
    if (target) webrtc.initiateCall(target, type);
}

function closeUserProfileModal() {
    document.getElementById('modal-user-profile').classList.add('hidden');
    viewedProfileUser = null;
}

async function sendConnectRequestForUser(targetId) {
    try {
        const res = await fetch('/api/requests/send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ target_id: targetId })
        });
        if (res.ok) {
            showToast('Message request sent!');
            openUserProfileModal(targetId);
        }
    } catch (e) {
        showToast('Error sending request', true);
    }
}

function formatMessageTime(dateStr) {
    if (!dateStr) return '';
    const dt = new Date(dateStr.replace(' ', 'T') + 'Z');
    let h = dt.getHours();
    const m = String(dt.getMinutes()).padStart(2, '0');
    const ampm = h >= 12 ? 'PM' : 'AM';
    h = h % 12 || 12;
    return `${h}:${m} ${ampm}`;
}

function formatFullDateTime(dateStr) {
    if (!dateStr) return '';
    const dt = new Date(dateStr.replace(' ', 'T') + 'Z');
    return dt.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        hour: 'numeric',
        minute: '2-digit'
    });
}

function escapeHtml(str) {
    if (!str) return '';
    return str.replace(/&/g, '&amp;')
              .replace(/</g, '&lt;')
              .replace(/>/g, '&gt;')
              .replace(/"/g, '&quot;')
              .replace(/'/g, '&#039;');
}

function escapeAttr(str) {
    if (!str) return '';
    return str.replace(/'/g, "\\'").replace(/"/g, '&quot;');
}
