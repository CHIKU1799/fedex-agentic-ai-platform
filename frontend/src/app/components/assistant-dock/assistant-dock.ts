import { Component, HostListener, ViewChild, computed, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { ApiService } from '../../services/api.service';
import { ChatComponent } from '../chat/chat';

/**
 * FedE where customers already look for help: the virtual assistant panel
 * docked at the bottom right of the home page. Guests can track; signed-in
 * customers get the full agent (same chat component as the app).
 */
@Component({
  selector: 'app-assistant-dock',
  standalone: true,
  imports: [ChatComponent, RouterLink],
  template: `
    <section class="dock" [class.dock--open]="open()" aria-label="FedE virtual assistant">
      <button class="dock__bar" type="button" (click)="toggle()" [attr.aria-expanded]="open()">
        <svg class="dock__icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-5 4v-4H6.5A2.5 2.5 0 0 1 4 13.5v-8Z"/><path d="M8.5 8h7M8.5 11h4"/></svg>
        <span class="dock__title">FedE Virtual Assistant</span>
        <span class="dock__toggle">{{ open() ? 'Minimise' : 'Open' }}</span>
      </button>
      <div class="dock__body">
        <app-chat [embedded]="true" [greeting]="greeting()" [starters]="starters()" />
        @if (!api.isSignedIn()) {
          <p class="dock__foot">Tracking is open to everyone. <a routerLink="/signin">Sign in</a> to change a delivery.</p>
        }
      </div>
    </section>
  `,
  styles: [`
    .dock { position: fixed; right: 24px; bottom: 0; z-index: 40; width: 400px; max-width: calc(100vw - 32px); display: flex; flex-direction: column; background: var(--surface); border: 1px solid var(--line-strong); border-bottom: none; border-radius: 14px 14px 0 0; box-shadow: 0 -12px 48px -18px rgba(46, 10, 92, .5); overflow: hidden; }
    .dock__bar { display: flex; align-items: center; gap: 10px; width: 100%; padding: 13px 16px; border: none; background: var(--purple); color: #fff; text-align: left; }
    .dock__bar:hover { background: var(--purple-deep); }
    .dock__icon { width: 22px; height: 22px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
    .dock__title { font-family: var(--font-display); font-weight: 700; font-size: 16.5px; letter-spacing: -0.01em; }
    .dock__toggle { margin-left: auto; font-size: 13px; font-weight: 600; color: rgba(255,255,255,.8); }
    .dock__body { display: none; flex-direction: column; height: min(540px, calc(100vh - 150px)); }
    .dock--open .dock__body { display: flex; }
    .dock__body app-chat { flex: 1; min-height: 0; display: block; }
    .dock__foot { padding: 8px 14px 10px; font-size: 12.5px; color: var(--muted); background: var(--paper); }
    .dock__foot a { font-weight: 600; }
    @media (max-width: 640px) {
      .dock { right: 0; left: 0; width: auto; max-width: none; border-radius: 14px 14px 0 0; border-left: none; border-right: none; }
      .dock__body { height: min(70vh, 520px); }
    }
  `]
})
export class AssistantDockComponent {
  /** Open by default on a desktop, a tab on a phone so it never covers the page. */
  open = signal(typeof window !== 'undefined' && window.innerWidth > 900);

  @ViewChild(ChatComponent) chat?: ChatComponent;

  greeting = computed(() => this.api.isSignedIn()
    ? 'Hello, I am FedE, the FedEx virtual assistant. Tell me what you need and I will make the change for you.'
    : 'Hello, I am FedE, the FedEx virtual assistant. Give me a tracking ID and I will find your package. Sign in and I can also move, hold, or redirect it.');

  starters = computed(() => this.api.isSignedIn()
    ? ['Where are my packages?', 'Reschedule FX100001 to Friday', 'Hold FX100006 for pickup']
    : ['Where is FX100001?', 'Will weather delay FX100001?']);

  /** The visitor has used the panel, so it no longer tucks itself away. */
  private touched = false;

  constructor(public api: ApiService) {}

  toggle(): void {
    this.touched = true;
    this.open.set(!this.open());
  }

  /** Greets at the top of the page, then steps aside so it does not cover what the visitor is reading. */
  @HostListener('window:scroll')
  onScroll(): void {
    if (!this.touched && this.open() && window.scrollY > 380 && !this.chat?.messages().length) this.open.set(false);
  }

  /** Open the panel and start (or ask consent for) the microphone. */
  speak(): void {
    this.touched = true;
    this.open.set(true);
    setTimeout(() => { if (!this.chat?.voice.listening()) this.chat?.toggleMic(); }, 60);
  }

  /** Open the panel and send a message, e.g. from the home page track bar. */
  ask(text: string): void {
    this.touched = true;
    this.open.set(true);
    setTimeout(() => this.chat?.ask(text), 60);
  }
}
