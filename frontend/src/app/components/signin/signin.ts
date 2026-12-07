import { Component, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { ApiService } from '../../services/api.service';

interface DemoCred { label: string; username: string; password: string; role: string; hint: string; }

// Demo access for evaluators, kept out of the way of the real sign-in form.
const DEMO_CREDS: DemoCred[] = [
  { label: 'Home recipient',         username: 'cust001', password: 'cust001-demo',     role: 'customer', hint: 'Three packages, one missed delivery to fix' },
  { label: 'Small business shipper', username: 'cust002', password: 'cust002-demo',     role: 'customer', hint: 'A delayed shipment to sort out' },
  { label: 'First-time customer',    username: 'cust003', password: 'cust003-demo',     role: 'customer', hint: 'A new shipment that can still be redirected' },
  { label: 'FedEx support agent',    username: 'agent',   password: 'fedex-agent-demo', role: 'agent',    hint: 'Operations, audit trail and the security map' },
];

@Component({
  selector: 'app-signin',
  standalone: true,
  imports: [FormsModule, RouterLink],
  templateUrl: './signin.html',
  styleUrl: './signin.css'
})
export class SignInComponent {
  username = signal('');
  password = signal('');
  error = signal('');
  loading = signal(false);
  demoCreds = DEMO_CREDS;
  /** Set when the app sent the user here because their session ended. */
  reason = signal('');

  constructor(private api: ApiService, private router: Router, route: ActivatedRoute) {
    route.queryParamMap.subscribe(q => this.reason.set(q.get('reason') || ''));
  }

  fill(cred: DemoCred): void {
    this.username.set(cred.username);
    this.password.set(cred.password);
    this.submit();
  }

  submit(): void {
    const u = this.username().trim();
    const p = this.password();
    if (!u || !p) { this.error.set('Enter a username and password.'); return; }
    this.loading.set(true);
    this.error.set('');

    this.api.login(u, p).subscribe({
      next: () => {
        this.loading.set(false);
        this.router.navigate(['/app']);
      },
      error: (err) => {
        this.loading.set(false);
        this.error.set(err?.error?.detail || 'Sign in failed. Check your credentials.');
      }
    });
  }
}
