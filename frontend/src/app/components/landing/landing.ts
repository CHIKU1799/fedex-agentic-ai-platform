import { Component, ViewChild, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { ApiService } from '../../services/api.service';
import { AssistantDockComponent } from '../assistant-dock/assistant-dock';

interface Job { key: string; label: string; action: string; icon: string; ask: (id: string) => string; }

const JOBS: Job[] = [
  { key: 'track', label: 'Track', action: 'Track',
    icon: 'M3 7.5 12 3l9 4.5v9L12 21l-9-4.5v-9ZM3 7.5 12 12l9-4.5M12 12v9',
    ask: id => `Where is ${id}?` },
  { key: 'change', label: 'Change a delivery', action: 'Change it',
    icon: 'M7 3v4M17 3v4M4 9h16M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM9 15l2 2 4-4',
    ask: id => `I want to reschedule ${id}. Which days work?` },
  { key: 'hold', label: 'Hold for pickup', action: 'Hold it',
    icon: 'M12 21s7-6.2 7-11.5A7 7 0 0 0 5 9.5C5 14.800 12 21 12 21ZM12 12a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5Z',
    ask: id => `Hold ${id} for pickup at a FedEx location` },
];

interface Capability { name: string; what: string; status: string; state: 'built' | 'partial' | 'planned'; }

/** The ten capabilities from the team's master document, with the honest status of each. */
const CAPABILITIES: Capability[] = [
  { name: 'No phone menu', what: 'The conversation starts with a question, never "press 1"', status: 'Built', state: 'built' },
  { name: 'Natural language', what: 'Track, hold, reschedule, redirect, cancel or ask for a person, in your own words', status: 'Built', state: 'built' },
  { name: 'Shipment data', what: 'Status, delivery window, route and weather risk', status: 'Built, on demo data', state: 'built' },
  { name: 'Action, not just information', what: 'The change is made in the same conversation and verified by read-back', status: 'Built', state: 'built' },
  { name: 'Sentiment and urgency', what: 'A calmer tone when frustrated and a faster path when urgent', status: 'Built, rule-based', state: 'built' },
  { name: 'Escalation to a person', what: 'On request, when FedE is unsure twice, or when you sound upset and stuck', status: 'Built, rules in code', state: 'built' },
  { name: 'Zero-repetition handoff', what: 'The agent receives a case summary and the shipment details', status: 'Built as a support case; live transfer planned', state: 'partial' },
  { name: 'Memory', what: 'Saved preferences per customer, never shared across customers', status: 'Built, basic', state: 'built' },
  { name: 'Omnichannel', what: 'Web chat and voice today; SMS, email and push alerts next', status: 'Partial', state: 'partial' },
  { name: 'Proactive outreach', what: 'A daily fleet watch warns you about delays, with options, before you call', status: 'Built, in-app alerts', state: 'built' },
];

/** Where each security control operates, in the order a request meets them. */
const LAYERS: { name: string; where: string; controls: string; planned?: string }[] = [
  { name: 'Browser', where: 'Your device', controls: 'Strict content security policy. The session token leaves with the tab. The microphone needs your consent and only text is sent.' },
  { name: 'In transit', where: 'Between you and FedE', controls: 'Encrypted with TLS, HTTPS only, enforced by HSTS.', planned: 'API gateway and web application firewall' },
  { name: 'API', where: 'Every request', controls: 'Signed sign-in tokens that expire, slow password hashing, rate limits, allow-listed origins, validated input, and logs that never hold what you wrote.', planned: 'Enterprise sign-in with MFA' },
  { name: 'AI agent', where: 'The planner and its tools', controls: 'Every message is screened for prompt injection. Tools are fixed into three tiers. Cancel and redirect wait for a confirmation the platform holds. An unclear request changes nothing.' },
  { name: 'Authorization point', where: 'The one place a change can happen', controls: 'The buttons, the API and the AI all pass the same check: your packages are yours, and only yours.' },
  { name: 'Data', where: 'The database', controls: 'Addresses, alerts, case summaries and preferences are encrypted at rest with AES-256-GCM. The audit trail is append-only and hash-chained, so an edit is detected. Emails, phone numbers and card numbers are masked before anything is stored.', planned: 'Managed database, key vault and rotation' },
  { name: 'AI provider boundary', where: 'What leaves for the model', controls: 'Card numbers are removed before a message goes to the AI provider. The prototype uses synthetic data only.', planned: 'FedEx-approved enterprise AI tenant' },
];

/**
 * Home page: the tracking bar every visitor expects, with FedE docked as the
 * virtual assistant. Whatever is typed here is answered in the assistant.
 */
@Component({
  selector: 'app-landing',
  standalone: true,
  imports: [RouterLink, AssistantDockComponent],
  templateUrl: './landing.html',
  styleUrl: './landing.css'
})
export class LandingComponent {
  jobs = JOBS;
  capabilities = CAPABILITIES;
  layers = LAYERS;
  job = signal<Job>(JOBS[0]);
  trackingId = signal('');
  hint = signal('');

  @ViewChild('dock') dock?: AssistantDockComponent;

  constructor(public api: ApiService, private router: Router) {}

  go(): void {
    const id = this.trackingId().trim().toUpperCase();
    if (!id) { this.hint.set('Enter a tracking ID first, for example FX100001.'); return; }
    this.hint.set('');
    this.dock?.ask(this.job().ask(id));
  }

  start(): void {
    this.router.navigate([this.api.isSignedIn() ? '/app' : '/signin']);
  }
}
