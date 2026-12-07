import { Component, OnInit, signal } from '@angular/core';
import { ApiService } from '../../services/api.service';

interface Control { layer: string; name: string; state: 'on' | 'attention' | 'planned'; detail: string; evidence: string; }
interface Layer { key: string; name: string; where: string; }

/**
 * Security map (agent role): every control, placed on the layer where it
 * operates, with its live state from the API. A request travels top to
 * bottom, so the list reads in the order the controls are met.
 */
@Component({
  selector: 'app-security-map',
  standalone: true,
  template: `
    <section class="card smap" aria-label="Security controls by layer">
      <header class="smap__head">
        <div>
          <h3>Security: where each control operates</h3>
          <p class="muted">A request travels down this list. Each control is checked against the running service.</p>
        </div>
        @if (data(); as d) {
          <p class="smap__count"><b>{{ d.counts.on }}</b> on<span> · </span><b>{{ d.counts.planned }}</b> planned@if (d.counts.attention) {<span> · </span><b class="smap__bad">{{ d.counts.attention }}</b> need attention}</p>
        }
      </header>

      @if (error()) { <p class="notice notice--bad">{{ error() }}</p> }

      @if (data(); as d) {
        <div class="smap__proof">
          <div>
            <span class="smap__k">Encryption at rest</span>
            <b>{{ d.encryption_at_rest.algorithm }}</b>
            <span>{{ d.encryption_at_rest.encrypted }} of {{ d.encryption_at_rest.checked }} stored values checked are ciphertext. Key: {{ d.encryption_at_rest.key_source }}.</span>
          </div>
          <div>
            <span class="smap__k">Encryption in transit</span>
            <b>TLS with HSTS</b>
            <span>Browser to edge to API over HTTPS only, enforced for two years.</span>
          </div>
          <div>
            <span class="smap__k">Audit trail</span>
            <b [class.smap__bad]="!d.audit.intact">{{ d.audit.intact ? 'Chain intact' : 'Chain broken at record ' + d.audit.broken_at }}</b>
            <span>{{ d.audit.records }} records linked by a keyed hash{{ d.audit.append_only ? ', append-only in the database' : '' }}.</span>
          </div>
        </div>

        <ol class="smap__layers">
          @for (l of d.layers; track l.key; let i = $index) {
            <li class="smap__layer">
              <div class="smap__where">
                <span class="smap__n">{{ i + 1 }}</span>
                <div><b>{{ l.name }}</b><span>{{ l.where }}</span></div>
              </div>
              <ul class="smap__controls">
                @for (c of controlsFor(d.controls, l.key); track c.name) {
                  <li [attr.data-state]="c.state">
                    <span class="smap__state">{{ c.state === 'on' ? 'On' : c.state === 'planned' ? 'Planned' : 'Check' }}</span>
                    <div><b>{{ c.name }}</b>@if (c.detail) {<span>{{ c.detail }}</span>}</div>
                  </li>
                }
              </ul>
            </li>
          }
        </ol>
      }
    </section>
  `,
  styles: [`
    .smap { padding: 22px 24px; }
    .smap__head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; flex-wrap: wrap; }
    .smap__count { font-size: 13.5px; color: var(--muted); white-space: nowrap; }
    .smap__count b { color: var(--ink); font-size: 16px; }
    .smap__bad { color: var(--bad) !important; }
    .smap__proof { margin-top: 16px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
    .smap__proof > div { background: var(--purple-soft); border-radius: var(--radius); padding: 14px 16px; display: flex; flex-direction: column; gap: 2px; }
    .smap__proof b { font-family: var(--font-display); font-size: 18px; color: var(--purple); }
    .smap__proof span { font-size: 13px; color: var(--ink); line-height: 1.4; }
    .smap__k { font-size: 11.5px !important; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; color: var(--muted) !important; }
    .smap__layers { list-style: none; margin-top: 18px; border-top: 1px solid var(--line); }
    .smap__layer { display: grid; grid-template-columns: 230px 1fr; gap: 20px; padding: 14px 0; border-bottom: 1px solid var(--line); }
    .smap__where { display: flex; gap: 12px; align-items: flex-start; }
    .smap__n { flex: none; width: 26px; height: 26px; border-radius: 50%; background: var(--purple); color: #fff; display: grid; place-items: center; font-family: var(--font-display); font-weight: 700; font-size: 13px; }
    .smap__where b { display: block; }
    .smap__where span:not(.smap__n) { display: block; font-size: 12.5px; color: var(--muted); line-height: 1.35; }
    .smap__controls { list-style: none; display: grid; gap: 8px; }
    .smap__controls li { display: grid; grid-template-columns: 62px 1fr; gap: 10px; align-items: baseline; }
    .smap__controls b { font-weight: 600; font-size: 14px; }
    .smap__controls div span { display: block; font-size: 13px; color: var(--muted); line-height: 1.4; }
    .smap__state { font-size: 11.5px; font-weight: 700; text-align: center; border-radius: 999px; padding: 2px 0; background: var(--ok-soft); color: var(--ok); }
    li[data-state="planned"] .smap__state { background: var(--paper); color: var(--muted); border: 1px dashed var(--line-strong); }
    li[data-state="planned"] b { color: var(--muted); }
    li[data-state="attention"] .smap__state { background: var(--bad-soft); color: var(--bad); }
    @media (max-width: 900px) {
      .smap__proof { grid-template-columns: 1fr; }
      .smap__layer { grid-template-columns: 1fr; gap: 10px; }
    }
  `]
})
export class SecurityMapComponent implements OnInit {
  data = signal<any>(null);
  error = signal('');

  constructor(private api: ApiService) {}

  ngOnInit(): void {
    this.api.getSecurityPosture().subscribe({
      next: (res) => this.data.set(res),
      error: () => this.error.set('The security posture could not be loaded. Try again in a moment.'),
    });
  }

  controlsFor(controls: Control[], layer: string): Control[] {
    return controls.filter(c => c.layer === layer);
  }
}
