default_theme = {
    "header": {
        "logo": {
            "show": True,
            "url": "https://www.nestcraftliving.com/assets/Image/nestcraft-logo.svg",
            "alt": "NestCraft Living",
            "height": "36px",
            "align": "left",
            "bgColor": "#ffffff",
            "paddingY": "20px",
            "borderColor": "#fee2e2"
        },
        "bgColor": "#ef4444",
        "bgGradientEnd": "#dc2626",
        "iconBg": "rgba(255,255,255,0.2)",
        "fontColor": "#ffffff",
        "titleFontSize": "26px",
        "titleFontWeight": "700",
        "subFontColor": "rgba(255,255,255,0.85)",
        "subFontSize": "15px",
        "subFontWeight": "400"
    },
    "body": {
        "bgColor": "#2563eb",             # changed from #ffffff (white) → now blue
        "fontColor": "#7f1d1d",
        "fontSize": "15px",
        "fontWeight": "400",
        "fontFamily": "Roboto",
        "link": {"color": "#dc2626", "textDecoration": "underline", "fontWeight": "500"},
        "heading": {"fontColor": "#991b1b", "fontSize": "18px", "fontWeight": "600"},
        "divider": {"color": "#fee2e2"},
        "pageBgColor": "#fef2f2",
        "card": {
            "bgColor": "#fef2f2",
            "borderColor": "#fecaca"
        },
        "badge": {
            "bgColor": "#fee2e2",
            "fontColor": "#dc2626"
        }
    },
    "footer": {
        "bgColor": "#fef2f2",
        "fontColor": "#b91c1c",
        "fontSize": "13px",
        "fontWeight": "400",
        "link": {"color": "#dc2626", "textDecoration": "none"},
        "legal": {"fontColor": "#f87171", "fontSize": "12px"},
        "socialIcons": {"show": True, "iconColor": "#f87171", "iconBg": "transparent"}
    }
}


templates = {
    "order-confirmation": {
    "_id": "6a4ca3405106d97e04a2bc79",
    "orderNumber": "ORD-NEST-00001003",
    "currency": "INR",
    "fulfillmentStatus": "unfulfilled",
    "createdAt": "2026-07-07 12:27 PM",
    "updatedAt": "2026-07-07 12:27 PM",
    "userId": "69abbff3-a941-45ed-88de-1ca3062d570c",

    "items": [
        {
            "productId": "6a21288af1ee06306fb24e89",
            "variantId": "6a21288af1ee06306fb24e8a",
            "name": "Minimalist Grey Fabric Sofa",
            "slug": "minimalist-grey-fabric-sofa",
            "sku": "minimalist-grey-fabric-sofa-3-Seater",
            "variantTitle": "3 Seater",
            "quantity": 1,
            "price": 38000,
            "compareAtPrice": 42000,
            "image": "https://picsum.photos/200/200?random=1",
            "selectedOptions": {
                "seating-capacity": "3 Seater",
                "color": "Grey",
                "material": "Fabric"
            }
        },
        {
            "productId": "6a21288af1ee06306fb24e90",
            "variantId": "6a21288af1ee06306fb24e91",
            "name": "Wooden Coffee Table",
            "slug": "wooden-coffee-table",
            "sku": "coffee-table-walnut",
            "variantTitle": "Walnut Finish",
            "quantity": 1,
            "price": 12000,
            "compareAtPrice": 15000,
            "image": "https://picsum.photos/200/200?random=2",
            "selectedOptions": {
                "color": "Walnut",
                "size": "Large"
            }
        }
    ],

    "pricing": {
        "subtotal": 50000,
        "shipping": 1000,
        "discount": 2500,
        "tax": 8730,
        "total": 57230
    },

    "shippingAddress": {
        "firstName": "Deepak",
        "lastName": "Rai",
        "email": "deepak@example.com",
        "phone": "+91 8899665522",
        "addressLine1": "Mohan Nagar",
        "addressLine2": "Ramnagariya",
        "city": "Jaipur",
        "state": "Rajasthan",
        "zipCode": "302033",
        "country": "India"
    },

    "billingAddress": {
        "firstName": "Deepak",
        "lastName": "Rai",
        "email": "deepak@example.com",
        "phone": "+91 8899665522",
        "addressLine1": "Mohan Nagar",
        "addressLine2": "Ramnagariya",
        "city": "Jaipur",
        "state": "Rajasthan",
        "zipCode": "302033",
        "country": "India"
    },

    "payment": {
        "method": "Credit Card",
        "paymentStatus": "Paid",
        "transactionId": "txn_6HJKL23992AA",
        "gateway": "Stripe"
    },

    "shipping": {
        "method": "Express Delivery",
        "trackingNumber": "TRK123456789IN",
        "carrier": "Blue Dart"
    },

    "statusHistory": [
        {
            "status": "Pending",
            "timestamp": "2026-07-07 12:27 PM"
        },
        {
            "status": "Confirmed",
            "timestamp": "2026-07-07 12:35 PM"
        },
        {
            "status": "Paid",
            "timestamp": "2026-07-07 12:36 PM"
        }
    ],
    "store": {
        "name": "NestCraft",
        "email": "support@nestcraft.com",
        "phone": "+91 9876543210",
        "website": "https://nestcraft.com",
        "logo": "https://www.nestcraftliving.com/assets/Image/nestcraft-logo.svg",
        "address": "Jaipur, Rajasthan"
    }
},
    "form-submission": {
    "submissionId": "SUB-2026-000482",
    "submittedAt": "2026-07-08 03:15 PM",
    "submitterEmail": "aarav.mehta@example.com",
    "sourceUrl": "https://nestcraft.com/pages/contact-us",
    "formData": {
        "full_name": "Aarav Mehta",
        "newsletter": True,
        "interests": ["Furniture", "Lighting"],
        "shipping_preference": {
            "method": "Express",
            "address": { "city": "Jaipur", "state": "Rajasthan" }
        },
        "previous_orders": [
            { "order_id": "ORD-1001", "amount": 4200 },
            { "order_id": "ORD-1042", "amount": 1899 }
        ]
    }
},
    "order-cancelled": "",
    "order-payment-failed": "",
    "order-delivery-cancelled": "",
    "customer-activation": {
    "name": "Test User",
    "email": "test@user.com",
    "createdAt": "10 Jun 2026, 10:54 AM",
},
    "header" : {
    "title": "Any Title",
    "subheading": "Any subheading",
    "customer": {
        "name": "Any Customer Name"
    },
    "theme": default_theme
    }
}




titleTemplate = {
    "order-confirmation": {
    "title": "Order Confirmed",
    "subheading": "Thanks for your purchase, Deepak!",
    "customer": {
        "name": "Deepak"
    },
    "theme": default_theme
    }
}