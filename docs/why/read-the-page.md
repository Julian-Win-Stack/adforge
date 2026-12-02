# Reading the page

You give the app a product link. It gives back this product's text, price and photos. The whole ad is made only from these ([ADR 2](../adr/0002-facts-come-only-from-the-page-and-the-user.md)).

**The problem:** a page shows more than one product: bundles, "you may also like", reviews. Once, a sweatshirt ad described the fit of the sweatpants in a bundle on the same page. The sentence really was on the page, so the fact check let it through.

**Why 3 Firecrawl calls, not one:** Firecrawl opens the page in a real browser.
- **Page read** gives all the page's text and every photo on it. That's about 60 photos on average and sometimes hundreds, review photos included. Picking the right ten or so out of that is really hard. The text is more reliable, a bit structured, and easy to filter. So I only take the text from it.
- **Marked screenshot** scrolls the whole page, numbers the pictures and takes one tall screenshot. The picker keeps selling photos wherever they appear, including the big photo at the top, bundle items and versions from the page's choosers. It leaves out distractions such as pictures that send shoppers to other products, logos and pop-ups.
- **Product record** brings the shop's prices and official gallery photos. The gallery can include versions the page loads only when a shopper clicks. The picker adds distinct gallery shots alongside the page's photos.

The copy call keeps the shop's words about this product, including prices written in its text. It lists offers separately and copies the terms as written, including bundles of this product, guarantees, shipping, returns and payment terms. The fact check treats those offers as the shop's claims. The list of product prices still comes from the shop's record, or from the page when it declares a single price.

The Producer also sees buyers' reviews and shoppers' questions and answers in their own section. Code keeps only words it can match back to the page. It keeps up to 20 entries of up to 800 characters each and records when those limits cut any.

Stock comes from the shop record or the page's declared data, by option when available. Rating and review count come from the page's declared data. The Producer sees `not on the page` for missing stock or rating. A sale deadline comes from the page's visible words. If those words give no deadline or show only a countdown, the Producer asks the owner before using one in an ad.

**Text test.** On 70 pages there were 102 sentences about other products. The copy step left them all out and kept 87% of the useful ones.

**Still can't read:** TikTok Shop, Chewy, Target, Temu. The user can paste the text and photos in instead.
