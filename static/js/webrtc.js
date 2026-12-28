/**
 * ChatPulse • WebRTC Calling Service (Audio & Video Calling)
 * Fixes mobile ICE candidate buffering, dedicated audio element playback,
 * camera fallback/flip, transient disconnect grace, and clean state resets.
 */

class WebRTCService {
    constructor() {
        this.pc = null;
        this.localStream = null;
        this.remoteStream = null;
        this.pendingIceCandidates = [];
        this.currentCall = null;
        this.callTimer = null;
        this.ringTimeout = null;
        this.disconnectGraceTimer = null;
        this.callSeconds = 0;
        this.isMuted = false;
        this.isVideoOff = false;
        this.facingMode = 'user';
        this.ringtoneAudio = null;
        this.ringtoneInterval = null;

        this.iceServers = {
            iceServers: [
                { urls: 'stun:stun.l.google.com:19302' },
                { urls: 'stun:stun1.l.google.com:19302' },
                { urls: 'stun:stun2.l.google.com:19302' },
                { urls: 'stun:stun3.l.google.com:19302' },
                { urls: 'stun:stun.cloudflare.com:3478' }
            ],
            iceCandidatePoolSize: 4
        };
    }

    // Play pleasant synthetic ringtone pattern using Web Audio API
    playRingtone() {
        this.stopRingtone();
        try {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) return;
            const ctx = new AudioCtx();
            const beep = () => {
                if (!this.ringtoneAudio) return;
                try {
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = 'sine';
                    osc.frequency.setValueAtTime(440, ctx.currentTime);
                    osc.frequency.setValueAtTime(480, ctx.currentTime + 0.18);
                    gain.gain.setValueAtTime(0.001, ctx.currentTime);
                    gain.gain.exponentialRampToValueAtTime(0.12, ctx.currentTime + 0.04);
                    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.55);
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.start();
                    osc.stop(ctx.currentTime + 0.58);
                } catch (_) {}
            };
            this.ringtoneAudio = { ctx };
            beep();
            this.ringtoneInterval = setInterval(beep, 1600);
        } catch (_) {}
    }

    stopRingtone() {
        if (this.ringtoneInterval) {
            clearInterval(this.ringtoneInterval);
            this.ringtoneInterval = null;
        }
        if (this.ringtoneAudio && this.ringtoneAudio.ctx) {
            try {
                this.ringtoneAudio.ctx.close();
            } catch (_) {}
            this.ringtoneAudio = null;
        }
    }

    // Initialize Local Media Stream with mobile-safe constraint fallbacks
    async getMedia(callType) {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            const err = new Error('Camera/Microphone requires HTTPS or localhost.');
            showToast(err.message, true);
            throw err;
        }

        const primaryConstraints = {
            audio: { echoCancellation: true, noiseSuppression: true },
            video: callType === 'video'
                ? { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: this.facingMode }
                : false
        };

        try {
            this.localStream = await navigator.mediaDevices.getUserMedia(primaryConstraints);
        } catch (primaryErr) {
            if (callType === 'video') {
                // Retry with generic constraints for mobile webviews/older cameras
                try {
                    this.localStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
                } catch (fallbackErr) {
                    console.error('Error accessing camera/microphone:', fallbackErr);
                    showToast('Camera/Microphone permission denied or unavailable: ' + fallbackErr.message, true);
                    throw fallbackErr;
                }
            } else {
                console.error('Error accessing microphone:', primaryErr);
                showToast('Microphone permission required: ' + primaryErr.message, true);
                throw primaryErr;
            }
        }

        const localVid = document.getElementById('local-video');
        if (localVid && callType === 'video') {
            localVid.srcObject = this.localStream;
            localVid.muted = true;
            localVid.play().catch(() => {});
        }
        return this.localStream;
    }

    // Start Outgoing Call
    async initiateCall(receiver, callType) {
        if (!currentUser || !receiver || !receiver.id) return;
        if (this.currentCall) {
            showToast('A call is already in progress.', true);
            return;
        }

        try {
            const permRes = await fetch(`/api/users/can-communicate/${encodeURIComponent(receiver.id)}`);
            const permData = await permRes.json();
            if (!permRes.ok || !permData.allowed) {
                showToast(permData.error || 'Cannot call this user until your request is accepted.', true);
                return;
            }
        } catch (_) {
            showToast('Unable to verify call permission.', true);
            return;
        }

        this.pendingIceCandidates = [];
        this.currentCall = {
            targetId: receiver.id,
            targetName: receiver.name,
            targetAvatar: receiver.avatar,
            callType: callType,
            isCaller: true,
            status: 'calling'
        };

        try {
            await this.getMedia(callType);
            this.createPeerConnection();

            this.localStream.getTracks().forEach(track => {
                this.pc.addTrack(track, this.localStream);
            });

            const offer = await this.pc.createOffer({
                offerToReceiveAudio: true,
                offerToReceiveVideo: callType === 'video'
            });
            await this.pc.setLocalDescription(offer);

            socket.emit('call_user', {
                caller_id: currentUser.id,
                receiver_id: receiver.id,
                call_type: callType,
                offer: offer
            });

            this.showActiveCallUI(receiver.name, receiver.avatar, callType, 'Calling...');

            // Auto-timeout after 45s if unanswered
            this.ringTimeout = setTimeout(() => {
                if (this.currentCall && this.callSeconds === 0 && !this.callTimer) {
                    showToast('No answer');
                    this.endCall('missed');
                }
            }, 45000);
        } catch (e) {
            console.error('Failed to initiate call:', e);
            this.cleanup();
        }
    }

    createPeerConnection() {
        this.pc = new RTCPeerConnection(this.iceServers);
        this.remoteStream = new MediaStream();

        this.pc.onicecandidate = (event) => {
            if (event.candidate && this.currentCall) {
                socket.emit('ice_candidate', {
                    target_id: this.currentCall.targetId,
                    candidate: event.candidate
                });
            }
        };

        this.pc.ontrack = (event) => {
            if (event.streams && event.streams[0]) {
                event.streams[0].getTracks().forEach(track => {
                    if (!this.remoteStream.getTracks().some(t => t.id === track.id)) {
                        this.remoteStream.addTrack(track);
                    }
                });
            } else if (event.track) {
                if (!this.remoteStream.getTracks().some(t => t.id === event.track.id)) {
                    this.remoteStream.addTrack(event.track);
                }
            }

            const remoteVid = document.getElementById('remote-video');
            if (remoteVid && this.currentCall && this.currentCall.callType === 'video') {
                remoteVid.srcObject = this.remoteStream;
                remoteVid.muted = false;
                remoteVid.play().catch(() => {});
            }

            // Always bind remote audio element so audio calls never fail in hidden containers
            const remoteAudio = document.getElementById('remote-audio');
            if (remoteAudio) {
                if (this.currentCall && this.currentCall.callType === 'video') {
                    // Video element plays both video+audio when visible; keep audio element muted to prevent echo
                    remoteAudio.srcObject = null;
                } else {
                    remoteAudio.srcObject = this.remoteStream;
                    remoteAudio.play().catch(() => {});
                }
            }
        };

        const handleState = () => {
            if (!this.pc) return;
            const state = this.pc.connectionState || this.pc.iceConnectionState;
            if (state === 'connected' || state === 'completed') {
                if (this.disconnectGraceTimer) {
                    clearTimeout(this.disconnectGraceTimer);
                    this.disconnectGraceTimer = null;
                }
                this.onCallConnected();
            } else if (state === 'disconnected') {
                if (!this.disconnectGraceTimer) {
                    this.disconnectGraceTimer = setTimeout(() => {
                        if (this.pc && (this.pc.connectionState === 'disconnected' || this.pc.iceConnectionState === 'disconnected')) {
                            this.endCall('completed');
                        }
                    }, 3500);
                }
            } else if (state === 'failed') {
                showToast('Call connection lost.', true);
                this.endCall('completed');
            }
        };

        this.pc.onconnectionstatechange = handleState;
        this.pc.oniceconnectionstatechange = handleState;
    }

    async flushPendingIceCandidates() {
        if (!this.pc || !this.pc.remoteDescription) return;
        const queued = this.pendingIceCandidates.splice(0, this.pendingIceCandidates.length);
        for (const candidate of queued) {
            try {
                await this.pc.addIceCandidate(new RTCIceCandidate(candidate));
            } catch (e) {
                console.error('Error flushing queued ICE candidate:', e);
            }
        }
    }

    // Handle incoming call offer from peer
    onIncomingCall(data) {
        if (this.currentCall) {
            // Busy on another call
            socket.emit('reject_call', {
                caller_id: data.caller_id,
                receiver_id: currentUser.id,
                call_type: data.call_type || 'audio'
            });
            return;
        }

        this.pendingIceCandidates = [];
        this.currentCall = {
            targetId: data.caller_id,
            targetName: data.caller_name,
            targetAvatar: data.caller_avatar,
            callType: data.call_type || 'audio',
            offer: data.offer,
            isCaller: false
        };

        this.playRingtone();

        const modal = document.getElementById('modal-incoming-call');
        document.getElementById('incoming-caller-name').textContent = data.caller_name;
        const handleEl = document.getElementById('incoming-caller-handle');
        if (handleEl) handleEl.textContent = `@${data.caller_username || 'user'}`;
        if (typeof updateAvatarElement === 'function') {
            updateAvatarElement(document.getElementById('incoming-avatar'), data.caller_avatar);
        }

        const badge = document.getElementById('incoming-call-type-badge');
        if (data.call_type === 'video') {
            badge.innerHTML = `<i class="fa-solid fa-video"></i> Incoming Video Call`;
        } else {
            badge.innerHTML = `<i class="fa-solid fa-phone"></i> Incoming Voice Call`;
        }

        modal.classList.remove('hidden');

        if (typeof notifyDevice === 'function') {
            notifyDevice(
                data.call_type === 'video' ? '📹 Incoming Video Call' : '📞 Incoming Voice Call',
                `${data.caller_name} is calling you`,
                { kind: 'call', caller_id: data.caller_id }
            );
        }

        this.ringTimeout = setTimeout(() => {
            if (this.currentCall && !this.currentCall.isCaller && !document.getElementById('modal-incoming-call').classList.contains('hidden')) {
                this.rejectCall();
            }
        }, 45000);
    }

    // Accept Incoming Call
    async acceptCall() {
        this.stopRingtone();
        if (this.ringTimeout) {
            clearTimeout(this.ringTimeout);
            this.ringTimeout = null;
        }
        document.getElementById('modal-incoming-call').classList.add('hidden');

        if (!this.currentCall) return;

        try {
            await this.getMedia(this.currentCall.callType);
            this.createPeerConnection();

            this.localStream.getTracks().forEach(track => {
                this.pc.addTrack(track, this.localStream);
            });

            await this.pc.setRemoteDescription(new RTCSessionDescription(this.currentCall.offer));
            await this.flushPendingIceCandidates();

            const answer = await this.pc.createAnswer();
            await this.pc.setLocalDescription(answer);

            socket.emit('answer_call', {
                caller_id: this.currentCall.targetId,
                answer: answer
            });

            this.showActiveCallUI(this.currentCall.targetName, this.currentCall.targetAvatar, this.currentCall.callType, 'Connecting...');
        } catch (e) {
            console.error('Failed to accept call:', e);
            this.rejectCall();
        }
    }

    // Handle Call Answered
    async onCallAnswered(data) {
        if (this.ringTimeout) {
            clearTimeout(this.ringTimeout);
            this.ringTimeout = null;
        }
        if (this.pc && data && data.answer) {
            try {
                await this.pc.setRemoteDescription(new RTCSessionDescription(data.answer));
                await this.flushPendingIceCandidates();
                const statusEl = document.getElementById('audio-call-status');
                if (statusEl && statusEl.textContent === 'Calling...') {
                    statusEl.textContent = 'Connecting...';
                }
            } catch (e) {
                console.error('Error setting remote answer:', e);
            }
        }
    }

    // Handle ICE Candidate (safely queues early candidates until pc + remoteDescription are ready)
    async onIceCandidate(data) {
        if (!data || !data.candidate) return;
        if (!this.pc || !this.pc.remoteDescription) {
            this.pendingIceCandidates.push(data.candidate);
            return;
        }
        try {
            await this.pc.addIceCandidate(new RTCIceCandidate(data.candidate));
        } catch (e) {
            console.error('Error adding ICE candidate:', e);
        }
    }

    onCallConnected() {
        this.stopRingtone();
        if (this.ringTimeout) {
            clearTimeout(this.ringTimeout);
            this.ringTimeout = null;
        }
        const statusEl = document.getElementById('audio-call-status');
        if (statusEl && !this.callTimer) statusEl.textContent = '00:00';
        this.startCallTimer();
    }

    startCallTimer() {
        if (this.callTimer) return;
        this.callSeconds = 0;
        this.callTimer = setInterval(() => {
            this.callSeconds++;
            const mins = String(Math.floor(this.callSeconds / 60)).padStart(2, '0');
            const secs = String(this.callSeconds % 60).padStart(2, '0');
            const formatted = `${mins}:${secs}`;

            const audioTimer = document.getElementById('audio-call-status');
            const videoTimer = document.getElementById('video-call-timer');
            if (audioTimer) audioTimer.textContent = formatted;
            if (videoTimer) videoTimer.textContent = formatted;
        }, 1000);
    }

    showActiveCallUI(name, avatar, callType, statusText) {
        const remoteFallback = document.getElementById('remote-video-fallback');
        if (remoteFallback) remoteFallback.classList.add('hidden');

        if (callType === 'video') {
            const modal = document.getElementById('modal-video-call');
            document.getElementById('video-call-name').textContent = name;
            document.getElementById('video-call-timer').textContent = statusText || '00:00';
            const fallbackAvatar = document.getElementById('video-fallback-avatar');
            if (fallbackAvatar && typeof updateAvatarElement === 'function') {
                updateAvatarElement(fallbackAvatar, avatar);
            }
            const fallbackName = document.getElementById('video-fallback-name');
            if (fallbackName) fallbackName.textContent = name;
            modal.classList.remove('hidden');
        } else {
            const modal = document.getElementById('modal-audio-call');
            document.getElementById('audio-call-name').textContent = name;
            document.getElementById('audio-call-status').textContent = statusText;
            const audioAvatar = document.getElementById('audio-call-avatar');
            if (audioAvatar && typeof updateAvatarElement === 'function') {
                updateAvatarElement(audioAvatar, avatar);
            }
            modal.classList.remove('hidden');
        }
    }

    toggleMute() {
        if (!this.localStream) return;
        const audioTrack = this.localStream.getAudioTracks()[0];
        if (audioTrack) {
            this.isMuted = !this.isMuted;
            audioTrack.enabled = !this.isMuted;
            const btnAudio = document.getElementById('btn-audio-mute');
            const btnVideo = document.getElementById('btn-video-mute');
            const icon = this.isMuted ? 'fa-solid fa-microphone-slash' : 'fa-solid fa-microphone';
            if (btnAudio) {
                btnAudio.innerHTML = `<i class="${icon}"></i>`;
                btnAudio.classList.toggle('active', this.isMuted);
            }
            if (btnVideo) {
                btnVideo.innerHTML = `<i class="${icon}"></i>`;
                btnVideo.classList.toggle('active', this.isMuted);
            }

            if (this.currentCall) {
                socket.emit('toggle_audio', {
                    target_id: this.currentCall.targetId,
                    is_muted: this.isMuted
                });
            }
        }
    }

    toggleCamera() {
        if (!this.localStream) return;
        const videoTrack = this.localStream.getVideoTracks()[0];
        if (videoTrack) {
            this.isVideoOff = !this.isVideoOff;
            videoTrack.enabled = !this.isVideoOff;
            const btn = document.getElementById('btn-video-cam');
            if (btn) {
                btn.innerHTML = `<i class="${this.isVideoOff ? 'fa-solid fa-video-slash' : 'fa-solid fa-video'}"></i>`;
                btn.classList.toggle('active', this.isVideoOff);
            }
            if (this.currentCall) {
                socket.emit('toggle_video', {
                    target_id: this.currentCall.targetId,
                    is_video_off: this.isVideoOff
                });
            }
        }
    }

    async flipCameraFacing() {
        if (!this.localStream || !this.currentCall || this.currentCall.callType !== 'video') return;
        const nextFacing = this.facingMode === 'user' ? 'environment' : 'user';
        try {
            const newStream = await navigator.mediaDevices.getUserMedia({
                video: { facingMode: nextFacing }
            });
            const newVideoTrack = newStream.getVideoTracks()[0];
            if (!newVideoTrack) return;

            const oldVideoTrack = this.localStream.getVideoTracks()[0];
            if (this.pc) {
                const sender = this.pc.getSenders().find(s => s.track && s.track.kind === 'video');
                if (sender) {
                    await sender.replaceTrack(newVideoTrack);
                }
            }
            if (oldVideoTrack) {
                this.localStream.removeTrack(oldVideoTrack);
                oldVideoTrack.stop();
            }
            this.localStream.addTrack(newVideoTrack);
            this.facingMode = nextFacing;

            const localVid = document.getElementById('local-video');
            if (localVid) {
                localVid.srcObject = this.localStream;
                localVid.play().catch(() => {});
            }
            newVideoTrack.enabled = !this.isVideoOff;
        } catch (err) {
            showToast('Could not switch camera on this device', true);
        }
    }

    toggleSpeaker() {
        const btn = document.getElementById('btn-audio-speaker');
        if (btn) {
            btn.classList.toggle('active');
            showToast(btn.classList.contains('active') ? 'Speaker enabled' : 'Earpiece enabled');
        }
    }

    endCall(status = 'completed') {
        this.stopRingtone();
        if (this.currentCall) {
            socket.emit('end_call', {
                caller_id: this.currentCall.isCaller ? currentUser.id : this.currentCall.targetId,
                receiver_id: this.currentCall.isCaller ? this.currentCall.targetId : currentUser.id,
                call_type: this.currentCall.callType,
                duration: this.callSeconds,
                status: this.callSeconds > 0 ? 'completed' : (status || 'missed')
            });
        }
        this.cleanup();
    }

    rejectCall() {
        this.stopRingtone();
        if (this.currentCall) {
            socket.emit('reject_call', {
                caller_id: this.currentCall.targetId,
                receiver_id: currentUser.id,
                call_type: this.currentCall.callType
            });
        }
        this.cleanup();
    }

    cleanup() {
        if (this.callTimer) {
            clearInterval(this.callTimer);
            this.callTimer = null;
        }
        if (this.ringTimeout) {
            clearTimeout(this.ringTimeout);
            this.ringTimeout = null;
        }
        if (this.disconnectGraceTimer) {
            clearTimeout(this.disconnectGraceTimer);
            this.disconnectGraceTimer = null;
        }
        this.callSeconds = 0;
        this.pendingIceCandidates = [];
        this.stopRingtone();

        if (this.localStream) {
            this.localStream.getTracks().forEach(track => track.stop());
            this.localStream = null;
        }
        if (this.remoteStream) {
            this.remoteStream.getTracks().forEach(track => track.stop());
            this.remoteStream = null;
        }

        if (this.pc) {
            try { this.pc.close(); } catch (_) {}
            this.pc = null;
        }

        ['local-video', 'remote-video', 'remote-audio'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.srcObject = null;
        });

        // Reset button icons and states
        const btnAudio = document.getElementById('btn-audio-mute');
        const btnVideoMute = document.getElementById('btn-video-mute');
        const btnCam = document.getElementById('btn-video-cam');
        if (btnAudio) {
            btnAudio.innerHTML = `<i class="fa-solid fa-microphone"></i>`;
            btnAudio.classList.remove('active');
        }
        if (btnVideoMute) {
            btnVideoMute.innerHTML = `<i class="fa-solid fa-microphone"></i>`;
            btnVideoMute.classList.remove('active');
        }
        if (btnCam) {
            btnCam.innerHTML = `<i class="fa-solid fa-video"></i>`;
            btnCam.classList.remove('active');
        }

        document.getElementById('modal-incoming-call').classList.add('hidden');
        document.getElementById('modal-audio-call').classList.add('hidden');
        document.getElementById('modal-video-call').classList.add('hidden');
        document.getElementById('remote-video-fallback')?.classList.add('hidden');

        this.currentCall = null;
        this.isMuted = false;
        this.isVideoOff = false;
        this.facingMode = 'user';

        if (typeof loadCallsHistory === 'function') {
            loadCallsHistory();
        }
    }
}

const webrtc = new WebRTCService();
