from __future__ import annotations

import re
from urllib.parse import urlsplit


_AMAZON_HOST_RE = re.compile(r"(?:^|\.)amazon\.[a-z]{2,3}(?:\.[a-z]{2})?$", re.IGNORECASE)
_EBAY_HOST_RE = re.compile(r"(?:^|\.)ebay\.[a-z]{2,3}(?:\.[a-z]{2})?$", re.IGNORECASE)
_BAMBU_STORE_PATHS = ("/products/", "/bundles/", "/collections/", "/pages/promotions/")

_SHOPPING_HOST_PATHS = {
    "store.bambulab.com": ("/products/", "/bundles/"),
    "aliexpress.com": ("/item/",),
    "temu.com": ("/goods.html", "-g-"),
    "ebay.com": ("/itm/",),
    "ebay.ca": ("/itm/",),
    "ebay.co.uk": ("/itm/",),
    "ebay.com.au": ("/itm/",),
    "ebay.de": ("/itm/",),
    "ebay.fr": ("/itm/",),
    "ebay.it": ("/itm/",),
    "ebay.es": ("/itm/",),
    "etsy.com": ("/listing/",),
    "walmart.com": ("/ip/",),
    "walmart.ca": ("/en/ip/",),
    "bestbuy.com": ("/site/",),
    "bestbuy.ca": ("/en-ca/product/",),
    "newegg.com": ("/p/",),
    "newegg.ca": ("/p/",),
}


def _normalized_host(url: str) -> str:
    return (urlsplit(str(url or "")).hostname or "").lower().removeprefix("www.")


def _is_bambu_store_host(host: str) -> bool:
    return host == "store.bambulab.com" or host.endswith(".store.bambulab.com")


def is_bambu_store_url(url: str) -> bool:
    return _is_bambu_store_host(_normalized_host(url))


def shopping_platform(url: str) -> str:
    host = _normalized_host(url)
    if _is_bambu_store_host(host):
        return "Bambu Lab Store"
    if host == "aliexpress.com" or host.endswith(".aliexpress.com"):
        return "AliExpress"
    if host == "temu.com" or host.endswith(".temu.com"):
        return "Temu"
    if _EBAY_HOST_RE.search(host):
        return "eBay"
    if _AMAZON_HOST_RE.search(host):
        return "Amazon"
    if host == "etsy.com" or host.endswith(".etsy.com"):
        return "Etsy"
    if host.startswith("walmart.") or ".walmart." in host:
        return "Walmart"
    if host.startswith("bestbuy.") or ".bestbuy." in host:
        return "Best Buy"
    if host.startswith("newegg.") or ".newegg." in host:
        return "Newegg"
    return ""


def is_product_page_url(url: str) -> bool:
    parsed = urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path = parsed.path.lower()
    if _is_bambu_store_host(host):
        return any(path.startswith(prefix) for prefix in _BAMBU_STORE_PATHS)
    if _AMAZON_HOST_RE.search(host):
        return any(marker in path for marker in ("/dp/", "/gp/product/", "/gp/aw/d/"))
    if _EBAY_HOST_RE.search(host):
        return "/itm/" in path
    for domain, prefixes in _SHOPPING_HOST_PATHS.items():
        if host == domain or host.endswith("." + domain):
            return any(prefix in path for prefix in prefixes)
    return False


PRODUCT_CAPTURE_SCRIPT = r"""
async options => {
    const sourceUrl = options.sourceUrl;
    const platform = options.platform || 'Store';
    const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
    const sourceHost = (() => {
        try { return new URL(sourceUrl).hostname.replace(/^www\./i, '').toLowerCase(); }
        catch (_error) { return ''; }
    })();
    const amazonCurrencies = {
        'amazon.ca': 'CAD', 'amazon.com': 'USD', 'amazon.co.uk': 'GBP',
        'amazon.co.jp': 'JPY', 'amazon.com.au': 'AUD', 'amazon.com.mx': 'MXN',
        'amazon.com.br': 'BRL', 'amazon.in': 'INR', 'amazon.sg': 'SGD',
        'amazon.ae': 'AED', 'amazon.sa': 'SAR', 'amazon.se': 'SEK',
        'amazon.pl': 'PLN', 'amazon.com.tr': 'TRY', 'amazon.eg': 'EGP',
        'amazon.de': 'EUR', 'amazon.fr': 'EUR', 'amazon.it': 'EUR',
        'amazon.es': 'EUR', 'amazon.nl': 'EUR', 'amazon.com.be': 'EUR',
        'amazon.ie': 'EUR'
    };
    const bambuCurrencies = {
        'ca.store.bambulab.com': 'CAD', 'us.store.bambulab.com': 'USD',
        'uk.store.bambulab.com': 'GBP', 'eu.store.bambulab.com': 'EUR',
        'au.store.bambulab.com': 'AUD', 'jp.store.bambulab.com': 'JPY'
    };
    const metadataCurrency = clean(
        document.querySelector('[itemprop="priceCurrency"]')?.content ||
        document.querySelector('meta[property="product:price:currency"]')?.content ||
        document.querySelector('meta[name="priceCurrency"]')?.content
    ).toUpperCase().match(/^[A-Z]{3}$/)?.[0] || '';
    const visibleCurrency = Array.from(document.querySelectorAll(
        '.a-price .a-offscreen, [data-buy-box-region="price"], [itemprop="price"]'
    )).map(node => clean(node.content || node.textContent)).join(' ')
        .match(/(?:^|[^A-Z])(CAD|USD|EUR|GBP|JPY|AUD|MXN|BRL|INR|SGD|AED|SAR|SEK|PLN|TRY|EGP)(?=[^A-Z]|$)/i)?.[1]
        ?.toUpperCase() || '';
    const confirmedCurrency = metadataCurrency || visibleCurrency || amazonCurrencies[sourceHost]
        || bambuCurrencies[sourceHost] || '';
    const visible = node => {
        if (!node || !node.isConnected) return false;
        const style = getComputedStyle(node);
        const rect = node.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const root = document.querySelector(
        'main, [role="main"], [class*="product-detail" i], [class*="productDetail" i], '
        + '[data-testid*="product" i], #dp, #CenterPanelInternal'
    ) || document.body;
    const cleanChoiceLabel = value => clean(value)
        .replace(/\/\*[\s\S]*?\*\//g, ' ')
        .replace(/https?:\/\/\S+/gi, ' ')
        .replace(/^(?:click|tap) to (?:select|choose)\s*/i, '')
        .replace(/\s*[{}].*$/, '')
        .trim();
    const labelFor = node => cleanChoiceLabel(
        node.querySelector('.swatch-title-text')?.textContent ||
        node.querySelector('.inline-twister-dim-title-value')?.textContent ||
        node.querySelector('.a-button-text')?.textContent ||
        node.getAttribute('aria-label') || node.getAttribute('title') ||
        node.getAttribute('data-title') || node.querySelector('img')?.alt ||
        node.textContent
    ).slice(0, 180);
    const groupLabel = (node, index) => {
        const amazonDimension = String(node.id || '').match(/inline-twister-expander-content-([a-z0-9_-]+)$/i)?.[1];
        if (amazonDimension) {
            return amazonDimension.replace(/[-_]+/g, ' ').replace(/\b\w/g, value => value.toUpperCase());
        }
        return cleanChoiceLabel(
            node.getAttribute('aria-label') || node.getAttribute('data-title') ||
            node.querySelector('legend, h2, h3, h4, [class*="title" i], [class*="label" i]')?.textContent ||
            node.previousElementSibling?.textContent || `Option ${index + 1}`
        ).slice(0, 120);
    };
    const priceSelectors = [
        '[itemprop="price"]', 'meta[property="product:price:amount"]',
        '[data-testid*="price" i]', '[class*="price--current" i]',
        '[class*="product-price-current" i]', '#corePrice_feature_div',
        '#priceblock_ourprice', '#priceblock_dealprice', '.a-price:not(.a-text-price)',
        '.x-price-primary', '[data-buy-box-region="price"]',
        '.wt-text-title-larger', '[class*="salePrice" i]', '[class*="price" i]'
    ];
    const formatPrice = value => {
        if (!confirmedCurrency) return '';
        const text = clean(value);
        const match = text.match(/(?:C?A?U?S?\$|\u20ac|\u00a3|\u00a5|\u20b9|\u20a9|\u20bd)?\s*\d[\d,]*(?:\.\d{1,2})?/);
        if (!match) return '';
        return `${clean(match[0])}${confirmedCurrency ? ` ${confirmedCurrency}` : ''}`;
    };
    const readAmazonPrice = () => {
        const containers = Array.from(root.querySelectorAll(
            '#corePrice_feature_div .a-price:not(.a-text-price), '
            + '[data-buy-box-region="price"] .a-price:not(.a-text-price), '
            + '#apex_desktop .a-price:not(.a-text-price), .a-price:not(.a-text-price)'
        ));
        for (const container of containers) {
            if (!visible(container)) continue;
            const offscreen = clean(container.querySelector('.a-offscreen')?.textContent);
            if (/\d[\d,]*\.\d{2}/.test(offscreen)) return formatPrice(offscreen);
            const whole = clean(container.querySelector('.a-price-whole')?.textContent).replace(/\D/g, '');
            const fraction = clean(container.querySelector('.a-price-fraction')?.textContent).replace(/\D/g, '');
            const symbol = clean(container.querySelector('.a-price-symbol')?.textContent) || '$';
            if (whole && fraction.length === 2) {
                return `${symbol}${whole}.${fraction}${confirmedCurrency ? ` ${confirmedCurrency}` : ''}`;
            }
        }
        return '';
    };
    const readPrice = () => {
        const amazonPrice = platform === 'Amazon' ? readAmazonPrice() : '';
        if (platform === 'Amazon') return amazonPrice || 'Price unavailable';
        const values = [];
        root.querySelectorAll(priceSelectors.join(',')).forEach(node => {
            if (node.tagName !== 'META' && !visible(node)) return;
            const value = clean(node.content || node.getAttribute('content') || node.textContent);
            if (!value || value.length > 100 || !/(?:C?A?U?S?\$|\u20ac|\u00a3|\u00a5|\u20b9|\u20a9|\u20bd)\s*\d|\d[\d.,]*\s*(?:CAD|USD|EUR|GBP)/i.test(value)) return;
            const formatted = formatPrice(value);
            if (formatted && !values.includes(formatted)) values.push(formatted);
        });
        return values.sort((a, b) => a.length - b.length)[0] || 'Price unavailable';
    };
    const choiceSelector = [
        '[role="radio"]', 'button', 'option',
        '[data-sku-id]', '[data-vid]', '[data-value-id]',
        '[class*="sku-item--image" i]', '[class*="sku-item--text" i]',
        'li[class*="swatch" i]', 'li[id^="color_name_"]', 'li[id^="size_name_"]'
    ].join(',');
    const groupSelectors = [
        'select[name*="variation" i]', 'select[id*="variation" i]',
        '[id^="variation_"]', '[role="radiogroup"]', '[data-variation-number]',
        '[data-testid*="variation" i]', '[data-testid*="variant" i]',
        '[class*="sku-item--property" i]', '[class*="sku-property" i]',
        '[class*="variation" i]', '[class*="variant" i]'
    ];
    const groups = [];
    const seenNodes = new Set();
    for (const candidate of root.querySelectorAll(groupSelectors.join(','))) {
        if (!visible(candidate) || seenNodes.has(candidate)) continue;
        let choices = [];
        if (candidate.matches('select')) {
            choices = Array.from(candidate.options).filter(option => option.value && !option.disabled);
        } else {
            choices = Array.from(candidate.querySelectorAll(choiceSelector)).filter(node => (
                visible(node) && !node.disabled && node.getAttribute('aria-disabled') !== 'true'
            ));
            choices = choices.filter((node, index, all) => !all.some((other, otherIndex) => (
                otherIndex !== index && other.contains(node) && labelFor(other) === labelFor(node)
            )));
        }
        let detectedGroupLabel = groupLabel(candidate, groups.length);
        const dimensionIdentity = [
            candidate.id || '', candidate.className || '',
            ...Array.from(candidate.querySelectorAll('[id]')).slice(0, 30).map(node => node.id)
        ].join(' ').toLowerCase();
        const semanticDimension = dimensionIdentity.match(
            /(?:^|[-_\s])(model|size|colou?r|style|capacity|quantity|material)(?:[-_\s]|$)/i
        )?.[1];
        const compactDimension = dimensionIdentity.replace(/[^a-z0-9]/g, '');
        if (/(?:numberofitems|itemcount|unitcount|packagequantity|packsize)/i.test(compactDimension)) {
            detectedGroupLabel = 'Quantity';
        } else if (semanticDimension) {
            detectedGroupLabel = semanticDimension.replace(/\b\w/g, value => value.toUpperCase());
        }
        if (/image thumbnails?|product (?:image|video)|media gallery/i.test(detectedGroupLabel)) continue;
        const unique = [];
        const labels = new Set();
        for (const choice of choices) {
            const label = labelFor(choice);
            if (!label || labels.has(label) || label.length > 180) continue;
            labels.add(label);
            unique.push({node: choice, label});
        }
        if (unique.length < 2 || unique.length > 80) continue;
        if (groups.some(group => candidate.contains(group.node) || group.node.contains(candidate))) continue;
        groups.push({node: candidate, label: detectedGroupLabel, choices: unique});
        seenNodes.add(candidate);
    }

    const maxCombinations = Math.max(1, Number(options.maxCombinations || 160));
    let combinations = [[]];
    for (const group of groups) {
        const expanded = [];
        for (const existing of combinations) {
            for (let index = 0; index < group.choices.length; index += 1) {
                expanded.push([...existing, index]);
                if (expanded.length >= maxCombinations) break;
            }
            if (expanded.length >= maxCombinations) break;
        }
        combinations = expanded;
        if (combinations.length >= maxCombinations) break;
    }
    if (!groups.length) combinations = [[]];
    let theoreticalCount = groups.reduce((total, group) => total * group.choices.length, 1);
    const captures = [];
    let schemaVariantMode = false;
    const activate = async choice => {
        const node = choice.node;
        if (node.tagName === 'OPTION') {
            const select = node.parentElement;
            select.value = node.value;
            select.dispatchEvent(new Event('input', {bubbles: true}));
            select.dispatchEvent(new Event('change', {bubbles: true}));
        } else {
            const stopNavigation = event => {
                if (event.target.closest('a[href]')) event.preventDefault();
            };
            document.addEventListener('click', stopNavigation, true);
            node.click();
            document.removeEventListener('click', stopNavigation, true);
        }
        await new Promise(resolve => setTimeout(resolve, platform === 'Amazon' ? 650 : 250));
    };
    for (const combination of combinations) {
        for (let groupIndex = 0; groupIndex < combination.length; groupIndex += 1) {
            await activate(groups[groupIndex].choices[combination[groupIndex]]);
        }
        const labels = combination.map((choiceIndex, groupIndex) => ({
            group: groups[groupIndex].label,
            choice: groups[groupIndex].choices[choiceIndex].label
        }));
        const pageText = clean(root.innerText).toLowerCase();
        captures.push({
            labels,
            choices: [...combination],
            price: readPrice(),
            available: !/(?:currently unavailable|out of stock|sold out|not available)/i.test(pageText.slice(0, 12000))
        });
    }

    if (platform === 'Bambu Lab Store' && !groups.length) {
        const schemaProducts = [];
        const seenSkus = new Set();
        const visitSchema = value => {
            if (Array.isArray(value)) {
                value.forEach(visitSchema);
                return;
            }
            if (!value || typeof value !== 'object') return;
            const types = Array.isArray(value['@type']) ? value['@type'] : [value['@type']];
            const offer = Array.isArray(value.offers) ? value.offers[0] : value.offers;
            const sku = clean(value.sku || value.productID);
            if (types.includes('Product') && sku && offer?.price != null && !seenSkus.has(sku)) {
                seenSkus.add(sku);
                schemaProducts.push({
                    sku,
                    name: clean(value.name),
                    price: Number(offer.price),
                    currency: clean(offer.priceCurrency).toUpperCase(),
                    available: !/OutOfStock|SoldOut|Discontinued/i.test(clean(offer.availability))
                });
            }
            Object.values(value).forEach(visitSchema);
        };
        document.querySelectorAll('script[type="application/ld+json"]').forEach(script => {
            try { visitSchema(JSON.parse(script.textContent)); } catch (_error) { }
        });
        if (schemaProducts.length > 1) {
            const productTitle = clean(document.querySelector('h1, [itemprop="name"]')?.textContent);
            captures.length = 0;
            schemaProducts.slice(0, maxCombinations).forEach((variant, index) => {
                const variantName = variant.name.replace(productTitle, '').replace(/^\s*-\s*/, '') || variant.name;
                const currency = variant.currency || confirmedCurrency;
                captures.push({
                    labels: [{group: 'Variant', choice: variantName}],
                    choices: [index],
                    price: `${variant.price.toFixed(2)}${currency ? ` ${currency}` : ''}`,
                    available: variant.available
                });
            });
            theoreticalCount = schemaProducts.length;
            schemaVariantMode = true;
        }
    }

    const numericPrice = value => {
        const match = String(value || '').replace(/,/g, '').match(/\d+(?:\.\d{1,2})?/);
        return match ? Number(match[0]) : null;
    };
    const quantityFor = labels => {
        for (const value of labels) {
            if (!/(?:quantity|number of items|count|pack|pieces?|pcs|units?)/i.test(value.group)) continue;
            const match = value.choice.match(/\b(\d{1,5})\b/);
            if (match && Number(match[1]) > 0) return Number(match[1]);
        }
        const combined = labels.map(value => `${value.group}: ${value.choice}`).join(' ');
        const match = combined.match(/(?:pack of|count|qty|quantity|number of items|pcs|pieces|units?)\D{0,10}(\d{1,5})|\b(\d{1,5})\s*(?:pack|count|pcs|pieces|units?)\b/i);
        return Number(match?.[1] || match?.[2]) || null;
    };
    captures.forEach(capture => {
        capture.numericPrice = numericPrice(capture.price);
        capture.quantity = quantityFor(capture.labels);
        capture.unitPrice = capture.numericPrice !== null && capture.quantity
            ? capture.numericPrice / capture.quantity : null;
    });
    const pricedCaptures = captures.filter(capture => capture.available && capture.numericPrice !== null);
    const unitCaptures = pricedCaptures.filter(capture => capture.unitPrice !== null);
    const comparisonPool = unitCaptures.length ? unitCaptures : pricedCaptures;
    const bestCapture = comparisonPool.reduce((best, capture) => {
        if (!best) return capture;
        const current = unitCaptures.length ? capture.unitPrice : capture.numericPrice;
        const previous = unitCaptures.length ? best.unitPrice : best.numericPrice;
        return current < previous ? capture : best;
    }, null);
    const bestIndex = bestCapture ? captures.indexOf(bestCapture) : -1;

    groups.forEach((group, groupIndex) => {
        group.choices.forEach((choice, choiceIndex) => {
            if (choice.node.tagName === 'OPTION') {
                choice.node.dataset.rbdOptionGroup = String(groupIndex);
                choice.node.dataset.rbdOptionChoice = String(choiceIndex);
                choice.node.parentElement.dataset.rbdOptionSelect = String(groupIndex);
                return;
            }
            const target = choice.node.closest('button, [role="radio"], li, [data-sku-id], [data-vid], [data-value-id]') || choice.node;
            target.dataset.rbdOptionGroup = String(groupIndex);
            target.dataset.rbdOptionChoice = String(choiceIndex);
        });
    });

    const clone = root.cloneNode(true);
    clone.querySelectorAll(
        'script, iframe, object, embed, form, input, textarea, '
        + 'select:not([data-rbd-option-select]), button:not([data-rbd-option-group]), '
        + 'header, nav, footer, aside, [role="navigation"], [role="dialog"], '
        + '[class*="recommend" i], [class*="related" i], [class*="sponsored" i], '
        + '[id*="recommend" i], [id*="related" i], [id*="sponsored" i], '
        + '#desktop-dp-sims_session-similarities, #sp_detail, #sims-consolidated-2_feature_div'
    ).forEach(node => node.remove());
    clone.querySelectorAll('h1, h2, h3, h4, [role="heading"]').forEach(heading => {
        if (!/(?:customers who bought this item also bought|frequently bought together|products? related to this item|you might also like|inspired by your browsing)/i.test(clean(heading.textContent))) return;
        const container = heading.closest(
            'section, [data-csa-c-type="widget"], [cel_widget_id], [class*="carousel" i], [class*="recommend" i]'
        );
        if (container && container !== clone) container.remove();
        else heading.parentElement?.remove();
    });
    if (!options.includeReviews) {
        clone.querySelectorAll(
            '#reviewsMedley, #customerReviews, #customer-reviews_feature_div, '
            + '[data-hook="review"], [data-hook="cr-filter-info-review-rating-count"], '
            + '[id*="reviews-medley" i], [class*="customer-review" i]'
        ).forEach(node => node.remove());
    } else {
        const reviewLimit = Math.max(1, Math.min(99, Number(options.reviewLimit || 5)));
        const reviewCandidates = Array.from(clone.querySelectorAll(
            '[data-hook="review"], [data-review-id], [itemprop="review"], '
            + '[class*="review-item" i], [class*="review-card" i], [class~="review"]'
        ));
        const reviews = reviewCandidates.filter(
            node => !reviewCandidates.some(other => other !== node && node.contains(other))
        );
        reviews.slice(reviewLimit).forEach(node => node.remove());
    }
    Array.from(clone.querySelectorAll('*'))
        .filter(node => /^sponsored$/i.test(clean(node.textContent)))
        .forEach(node => node.remove());
    clone.querySelectorAll('*').forEach(node => {
        for (const attribute of Array.from(node.attributes)) {
            if (/^on/i.test(attribute.name)) node.removeAttribute(attribute.name);
        }
        node.removeAttribute('contenteditable');
        if (node.matches('a[href]')) node.removeAttribute('href');
    });

    const captureStore = document.createElement('div');
    captureStore.hidden = true;
    captureStore.setAttribute('data-rbd-product-captures', encodeURIComponent(JSON.stringify({
        captures, bestIndex, usesUnitPrice: unitCaptures.length > 0, confirmedCurrency
    })));
    clone.appendChild(captureStore);

    if (schemaVariantMode) {
        const selector = document.createElement('label');
        selector.className = 'rbd-schema-variant-selector';
        const selectorLabel = document.createElement('strong');
        selectorLabel.textContent = 'Variant';
        const select = document.createElement('select');
        select.dataset.rbdOptionSelect = '0';
        captures.forEach((capture, index) => {
            const option = document.createElement('option');
            option.dataset.rbdOptionGroup = '0';
            option.dataset.rbdOptionChoice = String(index);
            option.textContent = `${capture.labels[0].choice} - ${capture.price}`;
            select.appendChild(option);
        });
        selector.append(selectorLabel, select);
        const heading = clone.querySelector('h1, [itemprop="name"]');
        if (heading) heading.insertAdjacentElement('afterend', selector);
        else clone.prepend(selector);
    }

    if (captures.length > 1) {
        const calculator = document.createElement('aside');
        calculator.id = 'rbd-best-value';
        calculator.innerHTML = '<strong data-rbd-value-title></strong><span data-rbd-value-choice></span><span data-rbd-value-price></span>';
        const firstControl = clone.querySelector('[data-rbd-option-group], [data-rbd-option-select]');
        const selectorRegion = firstControl?.closest('[role="radiogroup"], [id^="variation_"], [class*="variation" i], [class*="twister" i]');
        (selectorRegion?.parentElement || firstControl?.parentElement || clone).appendChild(calculator);
    }

    document.querySelectorAll('header, nav, footer, aside, [role="navigation"], [role="dialog"]')
        .forEach(node => node.remove());
    document.body.replaceChildren(clone);
    document.body.removeAttribute('class');
    document.body.removeAttribute('style');
    clone.id = 'rbd-offline-product';
    const masthead = document.createElement('header');
    masthead.id = 'rbd-offline-masthead';
    masthead.textContent = platform;
    document.body.prepend(masthead);
    const style = document.createElement('style');
    style.textContent = `
        html, body { min-height: 100%; }
        body { margin: 0 !important; background: ${options.windowBackground} !important; color: ${options.text} !important; }
        #rbd-offline-masthead { box-sizing: border-box; width: 100%; padding: 18px max(24px, calc((100% - 1180px) / 2)); background: #303030; color: #fff; font: 700 26px/1.1 Arial, sans-serif; }
        #rbd-offline-product { box-sizing: border-box; width: min(100%, 1180px); margin: 0 auto !important; padding: 24px 24px 64px; background: ${options.panelBackground} !important; color: ${options.text} !important; }
        #rbd-offline-product :where(*) { letter-spacing: 0 !important; max-width: 100%; }
        #rbd-offline-product :where(h1,h2,h3,h4,p,span,div,li,dt,dd,strong,label,table,tr,th,td) { color: ${options.text} !important; }
        #rbd-offline-product img, #rbd-offline-product video { max-width: 100% !important; height: auto !important; object-fit: contain !important; }
        [data-rbd-product-captures] { display: none !important; }
        [data-rbd-option-group], [data-rbd-option-select] { cursor: pointer !important; }
        .rbd-schema-variant-selector { display: grid; gap: 6px; width: min(100%, 560px); margin: 12px 0; }
        .rbd-schema-variant-selector select { box-sizing: border-box; width: 100%; padding: 9px 32px 9px 10px; border: 1px solid ${options.border}; border-radius: 4px; background: ${options.windowBackground}; color: ${options.text}; }
        .rbd-offline-selected { outline: 2px solid ${options.accent} !important; outline-offset: 1px; }
        .rbd-best-value-choice { box-shadow: 0 0 0 2px #ffb000 !important; }
        #rbd-best-value { box-sizing: border-box; display: grid; gap: 3px; width: min(100%, 360px); margin: 12px 0; padding: 10px 12px; border: 1px solid ${options.border}; border-left: 3px solid #ffb000; border-radius: 4px; background: ${options.windowBackground}; }
        #rbd-best-value strong { color: #ffb000 !important; font-size: 15px; }
        #rbd-best-value span { display: block; }
        #rbd-best-value [data-rbd-value-price] { font-weight: 700; }
    `;
    document.head.appendChild(style);
    const behavior = document.createElement('script');
    behavior.setAttribute('data-rbd-offline-script', 'product-selector');
    behavior.setAttribute('nonce', 'rbd-offline-product');
    behavior.textContent = `(() => {
        const store = document.querySelector('[data-rbd-product-captures]');
        if (!store) return;
        const data = JSON.parse(decodeURIComponent(store.dataset.rbdProductCaptures));
        const captures = data.captures || [];
        const selected = [...(captures[0]?.choices || [])];
        const controls = Array.from(document.querySelectorAll('[data-rbd-option-group][data-rbd-option-choice]'));
        const formatUnit = capture => {
            if (capture.unitPrice == null) return '';
            return capture.unitPrice.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2})
                + (data.confirmedCurrency ? ' ' + data.confirmedCurrency : '') + ' each';
        };
        const choiceText = capture => capture.labels.map(value => value.group + ': ' + value.choice).join(' / ');
        const setNativePrice = capture => {
            const match = String(capture.price || '').replace(/,/g, '').match(/(\d+)(?:\.(\d{1,2}))?/);
            document.querySelectorAll('.a-price .a-offscreen, [itemprop="price"]').forEach(node => { node.textContent = capture.price; });
            if (!match) return;
            document.querySelectorAll('.a-price-whole').forEach(node => { node.textContent = match[1]; });
            document.querySelectorAll('.a-price-fraction').forEach(node => { node.textContent = (match[2] || '00').padEnd(2, '0'); });
        };
        const render = () => {
            controls.forEach(control => {
                const group = Number(control.dataset.rbdOptionGroup);
                const choice = Number(control.dataset.rbdOptionChoice);
                const active = selected[group] === choice;
                control.classList.toggle('rbd-offline-selected', active);
                if (control.hasAttribute('aria-checked')) control.setAttribute('aria-checked', active ? 'true' : 'false');
                const best = captures[data.bestIndex]?.choices?.[group] === choice;
                control.classList.toggle('rbd-best-value-choice', best);
            });
            const capture = captures.find(value => value.choices.every((choice, index) => selected[index] === choice));
            if (capture) setNativePrice(capture);
            const best = captures[data.bestIndex];
            const calculator = document.querySelector('#rbd-best-value');
            if (!calculator || !best) return;
            calculator.querySelector('[data-rbd-value-title]').textContent = data.usesUnitPrice ? 'Best value' : 'Lowest price';
            calculator.querySelector('[data-rbd-value-choice]').textContent = choiceText(best);
            calculator.querySelector('[data-rbd-value-price]').textContent = best.price + (formatUnit(best) ? ' - ' + formatUnit(best) : '');
        };
        controls.forEach(control => control.addEventListener('click', event => {
            event.preventDefault();
            selected[Number(control.dataset.rbdOptionGroup)] = Number(control.dataset.rbdOptionChoice);
            render();
        }));
        document.querySelectorAll('[data-rbd-option-select]').forEach(select => select.addEventListener('change', () => {
            const option = select.selectedOptions[0];
            if (option?.dataset.rbdOptionChoice == null) return;
            selected[Number(option.dataset.rbdOptionGroup)] = Number(option.dataset.rbdOptionChoice);
            render();
        }));
        render();
    })();`;
    document.body.appendChild(behavior);
    return {
        cleaned: true,
        optionGroups: groups.length || (schemaVariantMode ? 1 : 0),
        combinations: captures.length,
        theoreticalCount,
        confirmedCurrency,
        textLength: clean(clone.innerText).length
    };
}
"""
