import { Component, signal, ViewChild, ElementRef, Input } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { CommonModule } from '@angular/common';
import { ApiService } from '../../services/api.service';
import { Heard, VoiceService } from '../../services/voice.service';
import { JourneyMapComponent, JourneyData } from '../journey-map/journey-map';

interface TrackingCard {
  tracking_id: string;
  status: string;
  location?: string;
  eta?: string;
  destination?: string;
}

interface ActionChip {
  tool: string;
  ok: boolean;
  verified?: boolean;
  requiresConfirmation?: boolean;
  held?: boolean;
  trackingId?: string;
  arguments?: Record<string, any>;
}

interface PendingConfirmation {
  tool: string;
  trackingId: string;
  summary: string;
  detail: string;
}

interface WeatherReport {
  available: boolean;
  reason?: string;
  location?: string;
  forecast_date?: string;
  risk?: string;
  conditions?: string;
  temperature_max_c?: number;
  temperature_min_c?: number;
  eta_within_forecast?: boolean;
  note?: string | null;
}

interface OutlookDay {
  date: string;
  risk: string;
  conditions: string;
}

interface DeliveryOutlook {
  tracking_id: string;
  recommended_date?: string | null;
  days: OutlookDay[];
}

interface ChatMessage {
  role: 'user' | 'ai';
  text: string;
  /** Set when the customer spoke this message instead of typing it. */
  heard?: { confidence: number | null; lang: string };
  actions?: ActionChip[];
  card?: TrackingCard;
  shipments?: TrackingCard[];
  weather?: WeatherReport;
  weatherTrackingId?: string;
  notificationCreated?: boolean;
  outlook?: DeliveryOutlook;
  journey?: JourneyData;
  /** The agent needs an explicit yes before a high-impact change. */
  confirmation?: PendingConfirmation;
  /** The platform caught and corrected an unbacked claim in this reply. */
  integrity?: 'corrected' | 'overridden';
  /** Rendered once the customer has answered the confirmation. */
  confirmationAnswered?: boolean;
  /** What the understanding layer picked up: mood, urgency, clarity. */
  signals?: { intentLabel: string; trackingId: string; sentiment: string; urgency: string; lowConfidence: boolean };
  /** The escalation policy offered a person, or opened a case itself. */
  escalation?: { action: 'offer' | 'auto' | 'requested'; caseId: string; reason: string };
  escalationAnswered?: boolean;
  /** The platform held this turn to read-only. */
  guardrail?: 'injection_screened' | 'low_confidence_hold';
}

const SUGGESTIONS = [
  'Where are my packages?',
  'Reschedule FX100001 to Friday',
  'Will weather delay FX100001?',
  'Hold FX100006 for pickup',
  'I need FX100001 before Friday',
  'My package arrived damaged',
];

// What the customer wanted, in their words, for each tool the agent chose.
const INTENT_LABELS: Record<string, string> = {
  track_shipment: 'Find a package',
  reschedule_delivery: 'Change the delivery date',
  redirect_package: 'Send it to another address',
  cancel_shipment: 'Cancel a shipment',
  list_customer_shipments: 'See my packages',
  get_customer_notifications: 'See my alerts',
  check_weather_impact: 'Check for weather delays',
  suggest_delivery_dates: 'Find a good delivery day',
  hold_at_location: 'Hold it for pickup',
  plan_optimal_route: 'See the route',
  save_customer_preference: 'Remember a preference',
  get_customer_preferences: 'Recall my preferences',
  create_support_case: 'Report a problem',
  set_delivery_commitment: 'Deliver by a deadline',
  get_delivery_commitments: 'Check my delivery goals',
};
// The details FedE picked out of the sentence, by tool argument.
const DETAIL_LABELS: Record<string, string> = {
  tracking_id: 'Package', new_date: 'Date', new_address: 'Address', target_date: 'Needed by',
  deadline: 'Needed by', reason: 'Reason', value: 'Preference', issue_type: 'Problem', description: 'Details',
};

// Friendly labels for the tools the agent can invoke.
const TOOL_LABELS: Record<string, string> = {
  track_shipment: 'Tracked shipment',
  reschedule_delivery: 'Rescheduled delivery',
  redirect_package: 'Redirected package',
  cancel_shipment: 'Cancelled shipment',
  list_customer_shipments: 'Listed packages',
  get_customer_notifications: 'Fetched notifications',
  check_weather_impact: 'Checked weather risk',
  suggest_delivery_dates: 'Suggested delivery dates',
  hold_at_location: 'Requested hold for pickup',
  plan_optimal_route: 'Planned optimal route',
  save_customer_preference: 'Remembered your preference',
  get_customer_preferences: 'Recalled your preferences',
  create_support_case: 'Opened a support case',
  set_delivery_commitment: 'Took on your delivery goal',
  get_delivery_commitments: 'Checked your delivery goals',
};

@Component({
  selector: 'app-chat',
  standalone: true,
  imports: [FormsModule, CommonModule, JourneyMapComponent],
  templateUrl: './chat.html',
  styleUrl: './chat.css'
})
export class ChatComponent {
  /** Docked inside the virtual assistant panel: no page heading, tighter layout. */
  @Input() embedded = false;
  /** First line shown in the docked panel before any message. */
  @Input() greeting = '';
  /** Suggestions offered in the docked panel. */
  @Input() starters: string[] = [];

  query = signal('');
  messages = signal<ChatMessage[]>([]);
  loading = signal(false);
  suggestions = SUGGESTIONS;

  // Stable per-session id so the agent has multi-turn memory.
  private readonly sessionId =
    (typeof crypto !== 'undefined' && 'randomUUID' in crypto)
      ? crypto.randomUUID()
      : 'sess-' + Math.floor(Math.abs(Math.sin(Date.now())) * 1e9);

  @ViewChild('scrollAnchor') scrollAnchor?: ElementRef<HTMLDivElement>;

  /** The customer's latest message, used to interpret the reply. */
  private lastQuery = '';

  /** The microphone was tapped before consent: show the short consent note. */
  askConsent = signal(false);
  /** The message being answered was spoken, so the reply is read aloud. */
  private spokenTurn = false;
  private pendingHeard: Heard | null = null;

  /** A label photo is being read. */
  scanning = signal(false);
  /** One line about the last scan: what was found, or why nothing was. */
  scanNote = signal('');
  scanFailed = signal(false);

  constructor(private api: ApiService, public voice: VoiceService) {}

  // ── Scan a label ───────────────────────────────────

  /** Largest photo the API accepts; checked here so the customer hears early. */
  private static readonly MAX_PHOTO_BYTES = 4 * 1024 * 1024;

  onLabelPicked(event: Event): void {
    const input = event.target as HTMLInputElement;
    const photo = input.files?.[0];
    input.value = '';  // picking the same photo again should still fire
    if (!photo || this.scanning() || this.loading()) return;

    if (!this.api.currentUser()) return this.scanResult('Sign in to scan a label.', true);
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(photo.type)) {
      return this.scanResult('Please choose a JPEG, PNG or WebP photo.', true);
    }
    if (photo.size > ChatComponent.MAX_PHOTO_BYTES) {
      return this.scanResult('That photo is over 4 MB. Try a smaller one.', true);
    }

    this.scanning.set(true);
    this.scanNote.set('');
    this.api.scanLabel(photo).subscribe({
      next: found => {
        this.scanning.set(false);
        const how = found.method === 'barcode' ? 'from the barcode' : 'from the printed label';
        this.scanResult(`Read ${found.tracking_number} ${how}. The photo was not kept.`, false);
        this.ask(`Where is ${found.tracking_number}?`);
      },
      error: err => {
        this.scanning.set(false);
        const detail = typeof err?.error?.detail === 'string' ? err.error.detail : '';
        this.scanResult(detail || 'The label could not be read. Please type the tracking number.', true);
      },
    });
  }

  private scanResult(note: string, failed: boolean): void {
    this.scanNote.set(note);
    this.scanFailed.set(failed);
  }

  // ── Voice ──────────────────────────────────────────

  toggleMic(): void {
    if (this.voice.listening()) { this.voice.stop(); return; }
    if (!this.voice.consent()) { this.askConsent.set(true); return; }
    this.startListening();
  }

  allowMic(): void {
    this.voice.consent.set(true);
    this.askConsent.set(false);
    this.startListening();
  }

  private startListening(): void {
    if (this.loading()) return;
    this.voice.listen(heard => {
      this.pendingHeard = heard;
      this.query.set(heard.text);
      this.send();
    });
  }

  switchLang(): void {
    this.voice.lang.set(this.voice.lang() === 'en-IN' ? 'hi-IN' : 'en-IN');
  }

  heardLabel(h: { confidence: number | null; lang: string }): string {
    const how = h.lang === 'hi-IN' ? 'Heard in Hindi' : 'Heard by voice';
    return h.confidence === null ? how : `${how}, ${Math.round(h.confidence * 100)}% sure of the words`;
  }

  /** What FedE took the request to mean: the intent and the details it picked out. */
  understood(msg: ChatMessage): { intent: string; details: { label: string; value: string }[] } | null {
    const a = msg.actions?.find(x => INTENT_LABELS[x.tool] && (x.ok || x.requiresConfirmation)) || msg.actions?.[0];
    if (!a || !INTENT_LABELS[a.tool]) {
      // No tool ran: fall back to what the understanding layer made of the request.
      const g = msg.signals;
      if (!g || !g.intentLabel || ['Not clear yet', 'Greeting', 'Answer a confirmation', "Answer to FedE's question"].includes(g.intentLabel)) return null;
      return { intent: g.intentLabel, details: g.trackingId ? [{ label: 'Package', value: g.trackingId }] : [] };
    }
    const details: { label: string; value: string }[] = [];
    for (const [key, value] of Object.entries(a.arguments || {})) {
      if (DETAIL_LABELS[key] && value !== null && value !== undefined && String(value).trim()) {
        details.push({ label: DETAIL_LABELS[key], value: String(value).slice(0, 60) });
      }
    }
    return { intent: INTENT_LABELS[a.tool], details };
  }

  /** Replies may carry light markdown (bold, lists). Render that safely. */
  format(text: string): string {
    const safe = (text || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    return safe
      .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
      .replace(/^\s*[-*]\s+/gm, '\u2022 ')
      .replace(/\n{3,}/g, '\n\n');
  }

  toolLabel(tool: string): string {
    return TOOL_LABELS[tool] || tool;
  }

  /** Send a message on the customer's behalf (used by the home page track bar). */
  ask(text: string): void {
    this.useSuggestion(text);
  }

  useSuggestion(text: string): void {
    this.query.set(text);
    this.send();
  }

  send(): void {
    const q = this.query().trim();
    if (!q || this.loading()) return;

    const heard = this.pendingHeard;
    this.pendingHeard = null;
    this.spokenTurn = !!heard;
    if (!heard) this.voice.stopSpeaking();
    this.messages.update(m => [...m, heard
      ? { role: 'user', text: q, heard: { confidence: heard.confidence, lang: heard.lang } }
      : { role: 'user', text: q }]);
    this.lastQuery = q;
    this.query.set('');
    this.loading.set(true);
    this.scrollSoon();

    this.api.askAI(q, this.sessionId).subscribe({
      next: (res) => {
        const msg = this.toMessage(res.response);
        this.messages.update(m => [...m, msg]);
        this.maybeAttachJourney(msg);
        if (this.spokenTurn) this.voice.speak(msg.text);
        this.loading.set(false);
        this.scrollSoon();
      },
      error: () => {
        this.messages.update(m => [...m, { role: 'ai', text: 'FedE could not be reached. Check your connection and try again.' }]);
        this.loading.set(false);
        this.scrollSoon();
      }
    });
  }

  /** Normalize both the agentic and offline-fallback response shapes. */
  private toMessage(resp: any): ChatMessage {
    const msg: ChatMessage = { role: 'ai', text: '' };
    if (!resp) { msg.text = 'No response.'; return msg; }

    const data = resp.data || {};

    // Natural-language reply (agentic) or derived text (fallback).
    if (resp.response) {
      msg.text = resp.response;
    } else if (data.weather) {
      const w = data.weather as WeatherReport;
      msg.text = w.available
        ? `Forecast near ${w.location} around ${w.forecast_date}: ${w.conditions}. Delivery risk: ${w.risk}.`
        : (w.reason || 'Weather data is unavailable right now.');
    } else if (data.outlook) {
      msg.text = data.recommended_date
        ? `The earliest low-risk delivery date for ${data.tracking_id} is ${data.recommended_date}.`
        : `I could not find a low-risk date in the next week for ${data.tracking_id}.`;
    } else if (data.commitment_id) {
      msg.text = data.message
        || `Commitment ${data.commitment_id}: watching ${data.tracking_id} to arrive by ${data.target_date}.`;
    } else if (data.tracking_id && data.location) {
      msg.text = `Shipment ${data.tracking_id} is "${data.status}" at ${data.location}. ETA ${data.eta}.`;
    } else if (data.message) {
      msg.text = data.message;
    } else if (data.response) {
      msg.text = data.response;
    } else if (data.error) {
      msg.text = `Error: ${data.error}`;
    } else {
      msg.text = 'Done.';
    }

    // Offline replies carry the acknowledgement and the handoff line separately.
    if (resp.preface) msg.text = resp.preface + msg.text;
    if (resp.postscript) msg.text = msg.text + '\n\n' + resp.postscript;

    // Understanding signals, escalation and guardrail state from the platform.
    const u = resp.understanding;
    if (u) {
      msg.signals = { intentLabel: u.intent_label || '', trackingId: u.tracking_id || '', sentiment: u.sentiment || 'calm',
                      urgency: u.urgency || 'normal', lowConfidence: !!u.low_confidence };
    }
    const e = resp.escalation;
    if (e && ['offer', 'auto', 'requested'].includes(e.action)) {
      msg.escalation = { action: e.action, caseId: e.case_id || '', reason: e.reason || '' };
    }
    if (resp.guardrail === 'injection_screened' || resp.guardrail === 'low_confidence_hold') msg.guardrail = resp.guardrail;

    // Action chips (what the agent actually did), and whether it verified it.
    if (Array.isArray(resp.actions_taken) && resp.actions_taken.length) {
      const actions: ActionChip[] = resp.actions_taken.map((a: any) => ({
        tool: a.tool, ok: !!a.ok, verified: !!a.verified,
        requiresConfirmation: !!a.requires_confirmation,
        held: !!a.held,
        trackingId: a.arguments?.tracking_id, arguments: a.arguments,
      }));
      msg.actions = actions;
      // A tier-3 refusal becomes a verification pop-up: one clear yes or no.
      const pending = actions.find(a => a.requiresConfirmation);
      if (pending) msg.confirmation = this.describeConfirmation(pending);
    }
    if (resp.integrity === 'corrected' || resp.integrity === 'overridden') {
      msg.integrity = resp.integrity;
    }
    // Fallback: the agent asked for a yes in prose for a cancel or redirect
    // without calling the tool. Still give the customer the one-tap control.
    if (!msg.confirmation && !msg.actions?.length && this.lastQuery) {
      const m = /\b(cancel|redirect)\b[^A-Z]*?(FX\d{3,})/i.exec(this.lastQuery);
      if (m && /\bconfirm/i.test(msg.text)) {
        const tool = m[1].toLowerCase() === 'cancel' ? 'cancel_shipment' : 'redirect_package';
        msg.confirmation = this.describeConfirmation({ tool, ok: false, trackingId: m[2].toUpperCase() });
      }
    }

    // Weather risk card.
    if (data.weather) {
      msg.weather = data.weather as WeatherReport;
      msg.weatherTrackingId = data.tracking_id;
      msg.notificationCreated = !!data.notification_created;
    }

    // Delivery-date outlook strip.
    if (data.outlook?.days?.length) {
      msg.outlook = {
        tracking_id: data.tracking_id,
        recommended_date: data.recommended_date,
        days: data.outlook.days as OutlookDay[],
      };
    }

    // Journey payload (from the plan_optimal_route tool): render the map.
    if (data.route?.route?.hubs || data.route?.available === false) {
      msg.journey = data as JourneyData;
      if (!resp.response) {
        msg.text = `Here's how ${data.tracking_id} travels to you.`;
      }
    }

    // Inline tracking card / shipment list. Weather, outlook, journey and
    // commitment replies carry a tracking_id too, but render differently.
    if (data.tracking_id && data.location && !msg.weather && !msg.outlook
        && !msg.journey && !data.commitment_id) {
      msg.card = data as TrackingCard;
    }
    if (Array.isArray(data.shipments)) {
      msg.shipments = data.shipments as TrackingCard[];
    }


    return msg;
  }

  private describeConfirmation(a: ActionChip): PendingConfirmation {
    const id = a.trackingId || 'this shipment';
    if (a.tool === 'cancel_shipment') {
      return { tool: a.tool, trackingId: id, summary: `Cancel ${id}?`,
               detail: 'Cancelling cannot be undone. FedE will not cancel until you say yes.' };
    }
    const addr = a.arguments?.['new_address'];
    return { tool: a.tool, trackingId: id, summary: `Redirect ${id}${addr ? ' to ' + addr : ''}?`,
             detail: 'The package will go to the new address instead. FedE will not redirect until you say yes.' };
  }

  /** The customer answered the verification pop-up; tell the agent plainly. */
  answerConfirmation(msg: ChatMessage, yes: boolean): void {
    if (!msg.confirmation || this.loading()) return;
    const c = msg.confirmation;
    msg.confirmationAnswered = true;
    this.messages.update(m => [...m]);
    const verb = c.tool === 'cancel_shipment' ? 'cancel' : 'redirect';
    const addr = msg.actions?.find(a => a.requiresConfirmation)?.arguments?.['new_address'];
    this.query.set(yes
      ? `Yes, I confirm: ${verb} ${c.trackingId}${addr ? ' to ' + addr : ''}. Go ahead.`
      : `No, do not ${verb} ${c.trackingId}. Leave it as it is.`);
    this.send();
  }

  /** Mood, urgency and clarity chips; null when there is nothing worth showing. */
  mood(msg: ChatMessage): { label: string; kind: string }[] | null {
    const g = msg.signals;
    if (!g) return null;
    const chips: { label: string; kind: string }[] = [];
    if (g.sentiment === 'upset') chips.push({ label: 'You sound upset', kind: 'bad' });
    else if (g.sentiment === 'frustrated') chips.push({ label: 'You sound frustrated', kind: 'warn' });
    if (g.urgency === 'urgent') chips.push({ label: 'Urgent', kind: 'warn' });
    if (g.lowConfidence) chips.push({ label: 'Not sure I understood', kind: 'quiet' });
    return chips.length ? chips : null;
  }

  /** One tap to a person, from the escalation offer. */
  talkToPerson(msg: ChatMessage): void {
    if (this.loading()) return;
    msg.escalationAnswered = true;
    this.messages.update(m => [...m]);
    this.query.set('I want to talk to a person about this.');
    this.send();
  }

  /** Tracking replies get the animated journey map fetched alongside. */
  private maybeAttachJourney(msg: ChatMessage): void {
    const trackingId = msg.card?.tracking_id;
    if (!trackingId || msg.journey) return;
    this.api.getJourney(trackingId).subscribe({
      next: (j) => {
        msg.journey = j as JourneyData;
        this.messages.update(m => [...m]);  // re-emit so the map renders
        this.scrollSoon();
      },
      error: () => { /* map is a bonus — tracking card already rendered */ }
    });
  }

  statusClass(status: string): string {
    return 'badge--' + (status || 'unknown').toLowerCase().replace(/\s+/g, '-');
  }

  riskClass(risk?: string): string {
    return 'risk--' + (risk || 'unknown');
  }

  riskWord(risk?: string): string {
    if (risk === 'high') return 'Storm';
    if (risk === 'moderate') return 'Rain';
    return 'Clear';
  }

  /** One-click reschedule from the outlook strip. */
  rescheduleTo(trackingId: string, date: string): void {
    if (!trackingId || this.loading()) return;
    this.query.set(`Reschedule ${trackingId} to ${date}`);
    this.send();
  }

  private scrollSoon(): void {
    setTimeout(() => this.scrollAnchor?.nativeElement.scrollIntoView({ behavior: 'smooth' }), 50);
  }
}
