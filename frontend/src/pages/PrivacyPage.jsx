import React from 'react';
import { Shield } from 'lucide-react';
import { usePageMeta } from '@/hooks/usePageMeta';

const sections = [
  {
    title: '1. Information Collected',
    body: 'Lunara Sports does not require an account, and we never ask for your name or email. To count how many people use the site and which pages they open, your browser keeps a random number for this site that is not linked to you. With it we record the pages you open and when, whether you scrolled, clicked or typed on them (so we count people, not automated visits), your country, whether you use a phone or a computer, and the website that linked you here, if any. The country comes from Cloudflare, which delivers the site; we never store your IP address. Your display preferences (favorite team, text size, glow, time zone) stay in your browser.',
  },
  {
    title: '2. Cookies & Local Storage',
    body: "We use no cookies. Your browser's local storage keeps your display preferences and the random number above. Clearing this site's data in your browser removes both, and you get a new number on your next visit.",
  },
  {
    title: '3. Third-Party Services',
    body: "Lunara Sports retrieves sports data from ESPN's publicly available API (espn.com). We load fonts from Google Fonts (fonts.google.com). These third-party services have their own privacy policies. We do not share any user data with these services - requests are read-only data fetches.",
  },
  {
    title: '4. Analytics',
    body: 'We count visitors ourselves, as described in section 1. Each page record is deleted after 90 days, and the record of your random number 90 days after your last visit. We do not count browsers that send Global Privacy Control or Do Not Track. Cloudflare also adds Cloudflare Web Analytics: it uses no cookies and does not identify you, and it reports only totals, such as page views, how fast pages load, countries and browsers.',
  },
  {
    title: '5. Data Sharing',
    body: 'We do not sell, trade, rent, or otherwise share any data with third parties. Visitor records are used only to see how many people use the site and which pages they open.',
  },
  {
    title: "6. Children's Privacy",
    body: 'Lunara Sports is a general-audience informational service. We do not knowingly collect information from children under 13. The visitor records described above hold no names, contact details or IP addresses.',
  },
  {
    title: '7. Changes to This Policy',
    body: 'We may update this Privacy Policy from time to time. Changes will be reflected on this page with an updated revision date. Continued use of the Service after changes constitutes acceptance of the updated policy.',
  },
  {
    title: '8. Contact',
    body: "If you have questions or concerns about this Privacy Policy, please reach out through the project's GitHub repository or contact the development team directly.",
  },
];

export default function PrivacyPage() {
  usePageMeta('Privacy', 'How Lunara Sports handles data.');
  return (
    <div className="animate-intel">
      {/* Hero */}
      <div className="relative mb-8 rounded-lg border border-border bg-surface-card p-8 sm:p-12">
        <div className="relative z-10 flex items-center gap-6">
          <div className="h-16 w-16 rounded-lg bg-accent/10 border border-accent/20 flex items-center justify-center">
            <Shield className="h-8 w-8 text-accent" />
          </div>
          <div>
            <h1 className="t-title text-text-1">Privacy Policy</h1>
            <p className="t-label text-text-3 mt-2">Last updated: November 26, 2026</p>
          </div>
        </div>
      </div>

      {/* Content */}
      <div className="rounded-lg border border-border bg-surface-card p-6 sm:p-10 space-y-10">
        {sections.map((section, i) => (
          <div key={i} className="animate-intel" style={{ animationDelay: `${i * 0.05}s` }}>
            <h2 className="t-section text-text-1 mb-3">{section.title}</h2>
            <p className="t-body text-text-2">{section.body}</p>
            {i < sections.length - 1 && <div className="mt-10 border-b border-border" />}
          </div>
        ))}
      </div>
    </div>
  );
}
