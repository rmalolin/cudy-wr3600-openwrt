'use strict';
'require view';

return view.extend({
    render: function() {
        return E('div', {}, [
            E('h2', _('Firmware update')),
            E('p', _('The factory firmware slot is reserved for recovery. Updates run from factory firmware using a computer connected over Ethernet.')),
            E('p', _('Installation and slot switching are currently blocked: the kernel sources and device bootstate have not been verified.'))
        ]);
    },
    handleSaveApply: null,
    handleSave: null,
    handleReset: null
});
