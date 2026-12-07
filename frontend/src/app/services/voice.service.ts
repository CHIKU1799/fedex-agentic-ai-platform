import { Injectable, signal } from '@angular/core';

export type VoiceLang = 'en-IN' | 'hi-IN';
export interface Heard { text: string; confidence: number | null; lang: VoiceLang; }

/** Quiet time after the last word before the sentence is taken as finished. */
const SILENCE_MS = 2000;
/** Microphone switches itself off if nothing is said for this long. */
const IDLE_MS = 12000;

/**
 * Voice in and out for the assistant, using the browser's own speech engine.
 * The browser turns speech into text, so FedE only ever receives words, never
 * a recording. The microphone is on only while `listening()` is true and turns
 * itself off after a pause.
 */
@Injectable({ providedIn: 'root' })
export class VoiceService {
  readonly supported = typeof window !== 'undefined'
    && !!((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition);
  readonly canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window;

  /** The customer said yes to the microphone in this visit. */
  consent = signal(false);
  listening = signal(false);
  /** Words heard so far, shown live while the customer is talking. */
  interim = signal('');
  lang = signal<VoiceLang>('en-IN');
  speakReplies = signal(true);
  error = signal('');

  private recognition: any = null;
  private finalText = '';
  private confidences: number[] = [];
  private silenceTimer: any = null;
  private idleTimer: any = null;
  private onDone: ((h: Heard) => void) | null = null;

  listen(onDone: (h: Heard) => void): void {
    if (!this.supported) { this.error.set('Voice needs Chrome, Edge, or Safari. You can still type.'); return; }
    this.stop();
    this.stopSpeaking();
    const Ctor = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    const rec = new Ctor();
    rec.lang = this.lang();
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    this.recognition = rec;
    this.finalText = '';
    this.confidences = [];
    this.onDone = onDone;
    this.error.set('');
    this.interim.set('');

    rec.onresult = (event: any) => {
      let live = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const alt = event.results[i][0];
        if (event.results[i].isFinal) {
          this.finalText += alt.transcript + ' ';
          if (typeof alt.confidence === 'number' && alt.confidence > 0) this.confidences.push(alt.confidence);
        } else {
          live += alt.transcript;
        }
      }
      this.interim.set((this.finalText + live).trim());
      this.arm();
    };
    rec.onerror = (event: any) => {
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
        this.error.set('The microphone is blocked for this site. Allow it in the browser, or type instead.');
        this.consent.set(false);
      } else if (event.error !== 'aborted' && event.error !== 'no-speech') {
        this.error.set('FedE could not hear that. Tap the microphone and try again.');
      }
    };
    rec.onend = () => { if (this.recognition === rec) this.finish(); };

    try { rec.start(); } catch { this.error.set('The microphone could not start. Try again.'); return; }
    this.listening.set(true);
    this.idleTimer = setTimeout(() => this.finish(), IDLE_MS);
  }

  /** Stop listening now. Anything already heard is still delivered. */
  stop(): void {
    if (this.recognition) this.finish();
  }

  private arm(): void {
    clearTimeout(this.silenceTimer);
    clearTimeout(this.idleTimer);
    this.silenceTimer = setTimeout(() => this.finish(), SILENCE_MS);
  }

  private finish(): void {
    const rec = this.recognition;
    if (!rec) return;
    this.recognition = null;
    clearTimeout(this.silenceTimer);
    clearTimeout(this.idleTimer);
    try { rec.onresult = rec.onend = rec.onerror = null; rec.stop(); } catch { /* already stopped */ }
    this.listening.set(false);
    const text = this.normalize((this.interim() || this.finalText).trim());
    this.interim.set('');
    const confidence = this.confidences.length
      ? this.confidences.reduce((a, b) => a + b, 0) / this.confidences.length : null;
    const done = this.onDone;
    this.onDone = null;
    if (text && done) done({ text, confidence, lang: this.lang() });
  }

  /** Spoken tracking numbers arrive as "f x 100001" or "FX 100 001": join them back up. */
  normalize(text: string): string {
    return text
      .replace(/\bf\s*x\s*((?:\d\s*){6})/gi, (_m, d: string) => 'FX' + d.replace(/\s+/g, '') + ' ')
      .replace(/\s{2,}/g, ' ')
      .replace(/[.!?।]+$/u, '')
      .trim();
  }

  speak(text: string): void {
    if (!this.canSpeak || !this.speakReplies()) return;
    const clean = (text || '')
      .replace(/\*\*(.+?)\*\*/g, '$1')
      .replace(/[✓✔•]/g, '')
      .replace(/^\s*[-*•]\s+/gm, '')
      .replace(/\bFX(\d{6})\b/g, (_m, d: string) => 'F X ' + d.split('').join(' '))
      .replace(/\s+/g, ' ')
      .trim();
    if (!clean) return;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(clean);
    const hindi = /[\u0900-\u097F]/.test(clean);
    u.lang = hindi ? 'hi-IN' : 'en-IN';
    const voices = window.speechSynthesis.getVoices();
    const match = voices.find(v => v.lang === u.lang) || voices.find(v => v.lang.startsWith(u.lang.slice(0, 2)));
    if (match) u.voice = match;
    u.rate = 0.98;
    window.speechSynthesis.speak(u);
  }

  stopSpeaking(): void {
    if (this.canSpeak) window.speechSynthesis.cancel();
  }
}
