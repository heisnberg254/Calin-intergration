// Copyright (c) 2026, edwin@upande.com and contributors
// For license information, please see license.txt

frappe.ui.form.on('Water Meter', {
    refresh(frm) {
        if (frm.is_new()) return;

        if (frappe.user.has_role('Accounts Manager') || frappe.user.has_role('System Manager')) {
            add_credit_buttons(frm);
        }

        const label = frm.doc.house_number ? __('Reassign House Number') : __('Assign House Number');
        frm.add_custom_button(label, () => {
            frappe.prompt(
                [
                    {
                        fieldname: 'context_html',
                        fieldtype: 'HTML',
                        options: `<p>Customer: <b>${frappe.utils.escape_html(frm.doc.calin_customer_id || '—')}</b>
                            &middot; Site: <b>${frappe.utils.escape_html(frm.doc.site || '—')}</b></p>`
                    },
                    {
                        fieldname: 'house_number',
                        label: __('House Number'),
                        fieldtype: 'Data',
                        reqd: 1,
                        default: frm.doc.house_number || ''
                    }
                ],
                (values) => {
                    frappe.call({
                        method: 'upande_hydrax.upande_hydrax.api.assign_house_number',
                        args: {
                            meter_id: frm.doc.name,
                            house_number: values.house_number
                        },
                        freeze: true,
                        freeze_message: __('Assigning house number...'),
                        callback: () => {
                            frappe.show_alert({ message: __('House number assigned'), indicator: 'green' });
                            frm.reload_doc();
                        }
                    });
                },
                __('Assign House Number'),
                __('Assign')
            );
        });
    }
});


// Credit menu: reverse a token bought by mistake, clear the meter's credit,
// give credit. See upande_hydrax/credits.py.
const CREDITS = 'upande_hydrax.upande_hydrax.credits.';

function show_credit_result(title, r) {
    const m = r.message || {};
    const esc = frappe.utils.escape_html;
    const rows = [];
    (m.steps || []).forEach((s) => rows.push(`<li>${esc(s)}</li>`));
    if (m.clear_token) rows.push(`<li>${__('Clear-credit token to enter on the meter')}: <b>${esc(m.clear_token)}</b></li>`);
    if (m.credit_token) rows.push(`<li>${__('New token to enter after it')}: <b>${esc(m.credit_token)}</b></li>`);
    if (m.token && !m.steps) rows.push(`<li>${__('Token to enter on the meter')}: <b>${esc(m.token)}</b></li>`);
    frappe.msgprint({ title: title, indicator: 'green', message: `<ul>${rows.join('')}</ul>` });
}

function add_credit_buttons(frm) {
    const group = __('Credit');

    frm.add_custom_button(__('Reverse a token'), () => {
        frappe.call({
            method: CREDITS + 'get_reversible_tokens',
            args: { meter: frm.doc.name },
            callback: (r) => {
                const tokens = r.message || [];
                if (!tokens.length) {
                    frappe.msgprint(__('This meter has no paid top-up to reverse.'));
                    return;
                }
                const label = (t) => `${t.name} · ${frappe.datetime.str_to_user(t.created_date)} · KES ${format_number(t.amount_paid)} · ${t.total_unit} m³`;
                const d = new frappe.ui.Dialog({
                    title: __('Reverse a token'),
                    fields: [
                        { fieldtype: 'HTML', options: `<p class="text-muted">${__('The token comes off the meter (cancelled in Calin if not entered yet, otherwise the meter is cleared). What the customer keeps comes back as a new token, and the rest gets a Credit Note. Pay the refund out by hand.')}</p>` },
                        { fieldname: 'token_record', label: __('Token'), fieldtype: 'Select', reqd: 1,
                          options: tokens.map((t) => ({ value: t.name, label: label(t) })) },
                        { fieldname: 'keep_amount', label: __('KES the customer keeps'), fieldtype: 'Currency', reqd: 1, default: 0,
                          description: __('e.g. 2,000 of a 20,000 typo; 0 to refund it all') },
                        { fieldname: 'reason', label: __('Reason'), fieldtype: 'Small Text', reqd: 1 },
                    ],
                    primary_action_label: __('Reverse'),
                    primary_action(values) {
                        const t = tokens.find((x) => x.name === values.token_record);
                        frappe.confirm(
                            __('Refund KES {0} of token {1} and give back KES {2}? This changes the meter in Calin.',
                                [format_number(t.amount_paid - values.keep_amount), t.name, format_number(values.keep_amount)]),
                            () => {
                                d.hide();
                                frappe.call({
                                    method: CREDITS + 'reverse_token',
                                    args: values,
                                    freeze: true,
                                    freeze_message: __('Talking to Calin...'),
                                    callback: (res) => { show_credit_result(__('Token reversed'), res); frm.reload_doc(); },
                                });
                            }
                        );
                    },
                });
                d.show();
            },
        });
    }, group);

    frm.add_custom_button(__('Clear credit'), () => {
        frappe.prompt(
            [{ fieldname: 'reason', label: __('Reason'), fieldtype: 'Small Text', reqd: 1 }],
            (values) => frappe.confirm(
                __('Wipe ALL credit on meter {0}? The customer gets a clear-credit token to enter.', [frm.doc.name]),
                () => frappe.call({
                    method: CREDITS + 'clear_credit',
                    args: { meter: frm.doc.name, reason: values.reason },
                    freeze: true,
                    freeze_message: __('Talking to Calin...'),
                    callback: (res) => { show_credit_result(__('Credit cleared'), res); frm.reload_doc(); },
                })
            ),
            __('Clear credit'),
            __('Clear')
        );
    }, group);

    frm.add_custom_button(__('Give credit'), () => {
        frappe.prompt(
            [
                { fieldname: 'amount', label: __('KES of water to give'), fieldtype: 'Currency', reqd: 1,
                  description: __("Water at the meter's tariff, with no payment. Not counted as revenue.") },
                { fieldname: 'reason', label: __('Reason'), fieldtype: 'Small Text', reqd: 1 },
            ],
            (values) => frappe.confirm(
                __('Give meter {0} KES {1} of water with no payment?', [frm.doc.name, format_number(values.amount)]),
                () => frappe.call({
                    method: CREDITS + 'give_credit',
                    args: { meter: frm.doc.name, amount: values.amount, reason: values.reason },
                    freeze: true,
                    freeze_message: __('Talking to Calin...'),
                    callback: (res) => { show_credit_result(__('Credit generated'), res); frm.reload_doc(); },
                })
            ),
            __('Give credit'),
            __('Give')
        );
    }, group);
}
