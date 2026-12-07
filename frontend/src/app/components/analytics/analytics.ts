import { Component, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { ApiService } from '../../services/api.service';
import { SecurityMapComponent } from '../security-map/security-map';

/**
 * Operations (agent role): what FedE did across the fleet. Stat tiles,
 * deliveries at risk, fleet status, the recent-actions record, and a
 * button to run the fleet check now. Status colours always ride with a
 * text label, never colour alone.
 */
@Component({
  selector: 'app-analytics',
  standalone: true,
  imports: [CommonModule, SecurityMapComponent],
  templateUrl: './analytics.html',
  styleUrl: './analytics.css'
})
export class AnalyticsComponent implements OnInit {
  data = signal<any>(null);
  sweep = signal<any>(null);
  sweeping = signal(false);
  error = signal('');

  constructor(private api: ApiService) {}

  ngOnInit(): void {
    this.load();
  }

  load(): void {
    this.api.getAgentAnalytics().subscribe({
      next: (res) => this.data.set(res),
      error: (err) => this.error.set(
        err.status === 403
          ? 'Operations is only available to FedEx agents.'
          : 'Operations data could not be loaded. Try again in a moment.'),
    });
  }

  runSweep(): void {
    if (this.sweeping()) return;
    this.sweeping.set(true);
    this.api.runFleetWatch().subscribe({
      next: (res) => {
        this.sweep.set(res);
        this.sweeping.set(false);
        this.load();
      },
      error: () => {
        this.error.set('The fleet check did not finish. Try again in a moment.');
        this.sweeping.set(false);
      }
    });
  }

  objectEntries(obj: any): { key: string; value: any }[] {
    return Object.entries(obj || {}).map(([key, value]) => ({ key, value }));
  }

  /** Dash pattern for the success ring (circumference of r=27). */
  ringDash(rate: number | null): string {
    const c = 2 * Math.PI * 27;
    return `${Math.max(0, Math.min(1, rate ?? 0)) * c} ${c}`;
  }

  /** Fleet split in pipeline order, problems last, each with its own colour and a text label. */
  fleet(d: any): { total: number; attention: number; aria: string; rows: { key: string; label: string; value: number; share: number; color: string }[] } | null {
    const order: [string, string, string, boolean][] = [
      ['created', 'Label created', '#cdbde6', false],
      ['label_created', 'Label created', '#cdbde6', false],
      ['picked_up', 'Picked up', '#a98bd6', false],
      ['in_transit', 'In transit', '#7a4cc0', false],
      ['rescheduled', 'Rescheduled', '#6a3bb0', false],
      ['redirected', 'Redirected', '#5b2a9e', false],
      ['out_for_delivery', 'Out for delivery', '#4d148c', false],
      ['delivered', 'Delivered', '#157a4b', false],
      ['hold_requested', 'Held for pickup', '#e9b765', false],
      ['delayed', 'Delayed', '#d98a1c', true],
      ['delivery_attempt_failed', 'Delivery attempt failed', '#b4262a', true],
      ['exception', 'Problem', '#7d1418', true],
      ['cancelled', 'Cancelled', '#a39db4', false],
    ];
    const counts: Record<string, number> = d?.shipments_by_status || {};
    const total = Object.values(counts).reduce((a, b) => a + (+b || 0), 0);
    if (!total) return null;
    const known = new Set(order.map(o => o[0]));
    const rows = order.filter(o => counts[o[0]] > 0).map(([key, label, color]) =>
      ({ key, label, color, value: +counts[key], share: Math.round((+counts[key] / total) * 100) }));
    for (const [key, v] of Object.entries(counts)) {
      if (!known.has(key) && +v > 0) rows.push({ key, label: key.replace(/_/g, ' '), color: '#a39db4', value: +v, share: Math.round((+v / total) * 100) });
    }
    const attention = order.filter(o => o[3]).reduce((a, o) => a + (+counts[o[0]] || 0), 0);
    return { total, attention, rows, aria: 'Fleet by status: ' + rows.map(r => `${r.label} ${r.value}`).join(', ') };
  }

  /** A refusal by design (confirmation gate, permissions, rules), not an error. */
  stopped(a: any): boolean {
    const note = a?.note || '';
    return !a?.ok && (note.startsWith('Blocked pending customer confirmation') || note.startsWith('Refused:'));
  }

  /** Share of conversation turns with a given mood, as a whole percent. */
  moodShare(u: any, mood: string): number {
    return u?.turns ? Math.round(((u.sentiment?.[mood] || 0) / u.turns) * 100) : 0;
  }

  handoffs(u: any): number {
    const e = u?.escalations || {};
    return (e.requested || 0) + (e.auto || 0);
  }

  levelLabel(level: string): string {
    return level === 'critical' ? 'Act now' : level === 'high' ? 'High priority' : 'Standard';
  }

  /** Actions the success rate is measured over (falls back to the live count on older APIs). */
  measured(d: any): number {
    return d?.totals?.actions_measured ?? d?.totals?.agent_actions ?? 0;
  }

  pct(value: number | null): string {
    if (value === null || value === undefined) return 'n/a';
    return parseFloat((value * 100).toFixed(2)) + '%';
  }

  when(at: string | null): string {
    if (!at) return '';
    return new Date(at).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }
}
