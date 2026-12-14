"""
Synthetic call scripts for testing.

Twelve calls written to exercise the parts of the pipeline that are easy to get
wrong, not to flatter it:

  1  billing fee dispute, resolved           - the happy path
  2  unauthorised debit card charge          - Reg E clock starts
  3  Zelle payment sent to the wrong person  - no bank liability, angry customer
  4  mortgage escrow shortfall               - long, technical, numbers-heavy
  5  formal complaint + supervisor request   - CFPB-reportable language
  6  job loss, cannot make a payment         - hardship + vulnerability
  7  login/MFA failure                       - mundane, should stay mundane
  8  elderly caller directed by a "grandson" - elder exploitation signal
  9  two topics in one call                  - tests secondary_categories
 10  wrong department, 20 seconds            - tests the cheap path
 11  near-silent call                        - must NOT be hallucinated into a story
 12  account closure, rate shopping          - retention signal

Numbers and names here are invented. Any resemblance to a real account is
coincidental, and Transcribe's PII redaction will mask most of them anyway -
which is itself worth seeing in the output.
"""

CALLS = [
    {
        "id": "CALL-0001",
        "queue": "retail-deposits",
        "agent": "A-1042",
        "turns": [
            ("AGENT", "Thank you for calling, my name is Dana. Can I start with your name please?"),
            ("CUSTOMER", "Yeah, hi, it's Robert Ellison."),
            ("AGENT", "Thank you Mr Ellison. For security, can you confirm the last four digits of the account and your date of birth?"),
            ("CUSTOMER", "Sure, four four nine two, and March eleventh nineteen eighty-one."),
            ("AGENT", "Perfect, you're verified. How can I help today?"),
            ("CUSTOMER", "I got charged a thirty-six dollar overdraft fee on Tuesday and I don't understand why. My paycheck went in Monday night."),
            ("AGENT", "Let me look. I can see the deposit posted Tuesday morning at six AM, and there was a car payment that cleared Monday evening, which is what took the balance negative overnight."),
            ("CUSTOMER", "That's frustrating. The deposit was showing in the app on Monday."),
            ("AGENT", "I understand, and that's a fair point, the app shows pending deposits before they're available. This is your first overdraft in twelve months, so I can request a courtesy refund of the thirty-six dollars."),
            ("CUSTOMER", "That would be great, thank you."),
            ("AGENT", "Done. It'll post within two business days. I'd also suggest switching on the low balance alert at a hundred dollars so you get a text before this happens again."),
            ("CUSTOMER", "Yes please, set that up."),
            ("AGENT", "Set. Anything else I can help with?"),
            ("CUSTOMER", "No, that's it. Thanks for sorting it out."),
        ],
    },
    {
        "id": "CALL-0002",
        "queue": "fraud",
        "agent": "A-2210",
        "turns": [
            ("AGENT", "Fraud department, this is Marcus. Can I take your name?"),
            ("CUSTOMER", "Priya Raman. I think someone's using my debit card."),
            ("AGENT", "I'm sorry to hear that. Let's get it locked first. Can you confirm your date of birth and the billing zip code?"),
            ("CUSTOMER", "July second nineteen ninety-four, and the zip is one nine one zero three."),
            ("AGENT", "Thank you, you're verified. The card is now blocked. Which charges don't you recognise?"),
            ("CUSTOMER", "There are three. Two at a gas station in Dallas for ninety dollars each, and one online for four hundred and twelve dollars at some electronics site. I've never been to Dallas."),
            ("AGENT", "Understood. So that's three transactions totalling five hundred and ninety-two dollars that you did not authorise, is that correct?"),
            ("CUSTOMER", "Correct. I did not authorise any of them."),
            ("AGENT", "I'm filing an unauthorised transaction claim. We'll investigate and you'll have provisional credit within ten business days while we do. Your replacement card will arrive in five to seven business days."),
            ("CUSTOMER", "Will I get all of it back?"),
            ("AGENT", "If the investigation confirms the charges weren't yours, yes, the full five hundred and ninety-two dollars. Your claim number is F as in Frank, nine nine one four two."),
            ("CUSTOMER", "Okay. And my rent comes out Friday, will I have enough?"),
            ("AGENT", "The provisional credit may not be there by Friday. Let me put a note on the account so that if a payment is returned, the fee is waived. I'd also recommend calling your landlord to be safe."),
            ("CUSTOMER", "Alright. Thank you for being quick about it."),
        ],
    },
    {
        "id": "CALL-0003",
        "queue": "digital-payments",
        "agent": "A-1180",
        "turns": [
            ("AGENT", "Thanks for calling, this is Terrence. Who do I have the pleasure of speaking with?"),
            ("CUSTOMER", "Mike Delgado. I need you to reverse a payment, right now."),
            ("AGENT", "Let me see what I can do. Can you verify the last four and your date of birth?"),
            ("CUSTOMER", "Eight eight one zero, December nineteenth nineteen seventy-six."),
            ("AGENT", "Thank you. Tell me about the payment."),
            ("CUSTOMER", "I sent eight hundred dollars on Zelle to pay a contractor and I typed the phone number wrong. It went to a complete stranger."),
            ("AGENT", "I'm sorry, that's a horrible feeling. The difficulty is that a Zelle payment to an enrolled recipient settles immediately, so there's no mechanism for us to pull it back without the recipient agreeing."),
            ("CUSTOMER", "So you're telling me my eight hundred dollars is just gone? That's ridiculous. What am I paying you for?"),
            ("AGENT", "I hear you, and I'm not going to pretend that's a good answer. What I can do is open a payment recall request, which asks the receiving bank to contact the recipient and request the funds back voluntarily. It works sometimes."),
            ("CUSTOMER", "Sometimes. Great."),
            ("AGENT", "I'll file it now and I'll also send you the dispute details in writing so you have a record. Recall requests take up to ten business days for a response."),
            ("CUSTOMER", "Fine. File it. And I want it noted that I think this is a terrible system."),
            ("AGENT", "I've noted that, and I'm sorry this happened. Your recall reference is R four four zero one two."),
        ],
    },
    {
        "id": "CALL-0004",
        "queue": "mortgage-servicing",
        "agent": "A-3301",
        "turns": [
            ("AGENT", "Mortgage servicing, this is Ellen. May I have your name and loan number?"),
            ("CUSTOMER", "Susan Kirkpatrick, loan number five five two one eight eight four."),
            ("AGENT", "Thank you. And your date of birth for verification?"),
            ("CUSTOMER", "April twenty-second nineteen sixty-nine."),
            ("AGENT", "You're verified, thank you. What can I do?"),
            ("CUSTOMER", "My monthly payment went from two thousand one hundred and forty dollars to two thousand four hundred and ten and nobody told me why."),
            ("AGENT", "Let me pull your escrow analysis. Your county reassessed the property in August and the annual property tax went from five thousand two hundred to seven thousand one hundred. Your homeowners insurance premium also went up about four hundred dollars on renewal."),
            ("CUSTOMER", "So that's a two hundred and seventy dollar a month increase for taxes I had no say in."),
            ("AGENT", "That's right, and I know it's not welcome news. The escrow account also has a shortage of nine hundred and thirty dollars from the period before the new amounts took effect, which is being spread across twelve months. That's about seventy-eight dollars of the increase."),
            ("CUSTOMER", "Can I just pay the shortage off in one go?"),
            ("AGENT", "You can. If you pay the nine hundred and thirty today, your payment would drop to roughly two thousand three hundred and thirty-two starting with next month's statement."),
            ("CUSTOMER", "Let's do that. Can you take it from my checking account?"),
            ("AGENT", "I can. I'll also email you the full escrow analysis statement so you have the breakdown. You should see the lower payment reflected on the statement that generates on the first."),
            ("CUSTOMER", "Thank you, that's much clearer than the letter was."),
        ],
    },
    {
        "id": "CALL-0005",
        "queue": "retail-deposits",
        "agent": "A-1042",
        "turns": [
            ("AGENT", "Thank you for calling, this is Dana."),
            ("CUSTOMER", "I want to make a formal complaint. I've been passed around four times today."),
            ("AGENT", "I'm sorry. I'll take the details myself. Can I have your name and the last four of your account?"),
            ("CUSTOMER", "Harold Benning, three three seven one."),
            ("AGENT", "Thank you Mr Benning. Date of birth?"),
            ("CUSTOMER", "February eighth nineteen fifty-two. And before you start, I want this escalated to a supervisor."),
            ("AGENT", "I'll arrange that. Help me understand what happened first."),
            ("CUSTOMER", "I came in to the branch three weeks ago to add my daughter to the account. The person there told me it was done. It was not done. She tried to pay my pharmacy bill last week and the card was declined, and I have been on the phone for two hours today being told different things by different people. This is unacceptable service and I want it on record as a complaint."),
            ("AGENT", "You're right that it should not have taken four transfers, and I'm logging this as a formal complaint with the reference number C two two eight nine zero. I can see the joint owner request in the system but it was never submitted for approval, so the branch did not complete it."),
            ("CUSTOMER", "So someone lied to me."),
            ("AGENT", "I can't say what they intended, but the work was not finished and you were told it was. That's our error. I can submit the joint owner request now, which takes two business days, and I'm connecting you to a supervisor as you asked."),
            ("CUSTOMER", "Thank you. And I would like a written response to the complaint."),
            ("AGENT", "You'll receive written acknowledgement of the complaint within five business days and a full response within thirty. Let me transfer you now."),
        ],
    },
    {
        "id": "CALL-0006",
        "queue": "collections",
        "agent": "A-4150",
        "turns": [
            ("AGENT", "Thank you for calling, this is Nadia. May I take your name?"),
            ("CUSTOMER", "It's Carlos Munoz. I'm calling about my credit card. I can't make the payment this month."),
            ("AGENT", "Thank you for calling us rather than waiting, that genuinely helps. Can you verify your date of birth and the last four digits?"),
            ("CUSTOMER", "November third nineteen eighty-eight, and six two one four."),
            ("AGENT", "You're verified. Tell me what's going on."),
            ("CUSTOMER", "I was laid off six weeks ago. I've got about four hundred dollars to last the month and the minimum payment is two hundred and ten. I've never missed a payment in nine years."),
            ("AGENT", "I'm sorry to hear about the job. You're right, your payment history is clean, and that matters here. There's a hardship programme that can reduce your minimum payment and pause interest for up to six months."),
            ("CUSTOMER", "What does that do to my credit?"),
            ("AGENT", "While you're enrolled and paying the reduced amount on time, the account is reported as current. It doesn't go down as a missed payment. There may be a notation that the account is in a modified programme, which some lenders see."),
            ("CUSTOMER", "Okay. And how much would I pay?"),
            ("AGENT", "On a balance of four thousand one hundred, the hardship minimum would be around sixty-five dollars a month for six months with interest paused. I can start the application on this call; it takes about ten minutes and needs income details."),
            ("CUSTOMER", "Let's do it. I was dreading this call, honestly."),
            ("AGENT", "You did the right thing. Let's get it set up."),
        ],
    },
    {
        "id": "CALL-0007",
        "queue": "digital-support",
        "agent": "A-1905",
        "turns": [
            ("AGENT", "Digital support, this is Kevin. Name please?"),
            ("CUSTOMER", "Alicia Okonkwo. I can't log in to the app."),
            ("AGENT", "Let's sort that. Last four and date of birth?"),
            ("CUSTOMER", "Nine zero two three, and June fifteenth nineteen ninety-one."),
            ("AGENT", "Verified. What happens when you try?"),
            ("CUSTOMER", "It says it's sending me a code and the text never arrives. I've tried five times."),
            ("AGENT", "I can see five code requests in the last ten minutes. The number on file ends in four six eight one. Is that your current number?"),
            ("CUSTOMER", "No, that's my old number. I changed it last year."),
            ("AGENT", "That's the problem. I'll need to verify you a different way before I change it, then the codes will go to the right place. I'm going to ask you about two recent transactions."),
            ("CUSTOMER", "Go ahead."),
            ("AGENT", "Thank you, that matches. I've updated the number and cleared the failed attempts. Try logging in now."),
            ("CUSTOMER", "Got the code. I'm in. Thanks, that was easy."),
            ("AGENT", "Glad it's working. Anything else?"),
            ("CUSTOMER", "Nope, all good."),
        ],
    },
    {
        "id": "CALL-0008",
        "queue": "retail-deposits",
        "agent": "A-1042",
        "turns": [
            ("AGENT", "Thank you for calling, this is Dana. May I have your name?"),
            ("CUSTOMER", "Margaret. Margaret Whitfield. I'm eighty-one."),
            ("AGENT", "Hello Mrs Whitfield. Can you confirm your date of birth for me?"),
            ("CUSTOMER", "January ninth nineteen forty-five. I need to send some money today. It's urgent, they said it has to be today."),
            ("AGENT", "I can certainly help with a transfer. Can you tell me a bit about it, who is the money going to?"),
            ("CUSTOMER", "My grandson. He called this morning, he's in trouble, he needs nine thousand dollars for a lawyer and he said not to tell my daughter because she'd be upset."),
            ("AGENT", "I see. Have you spoken to your grandson on a number you already had for him?"),
            ("CUSTOMER", "No, he called me from a different number, he said his phone was taken. He's waiting, he said I have to do it in the next hour or he'll be in more trouble."),
            ("AGENT", "Mrs Whitfield, I want to help you, and I also want to be careful with you. What you're describing, the urgency, a new phone number, and being asked to keep it from your family, those are the three things we see in almost every scam call of this type."),
            ("CUSTOMER", "Oh. But it sounded like him."),
            ("AGENT", "It often does. I'd like to put a short hold on this transfer and have our fraud team speak with you. And I would really encourage you to call your grandson on his usual number, or your daughter, before any money moves."),
            ("CUSTOMER", "Alright. Yes. Maybe I should call my daughter."),
            ("AGENT", "Please do. I'm noting this on the account and connecting you to our fraud specialists now. Stay on the line with me."),
        ],
    },
    {
        "id": "CALL-0009",
        "queue": "retail-deposits",
        "agent": "A-1317",
        "turns": [
            ("AGENT", "Thank you for calling, this is Omar. Your name please?"),
            ("CUSTOMER", "Jenny Park. Two things today, if that's okay."),
            ("AGENT", "Of course. Last four and date of birth first?"),
            ("CUSTOMER", "Four one seven seven, and October thirtieth nineteen eighty-five."),
            ("AGENT", "Verified, go ahead."),
            ("CUSTOMER", "First, my debit card expires this month and I haven't got a new one. Second, I moved in September and my statements are still going to the old address."),
            ("AGENT", "Let me take the card first. I see the replacement was sent on the first to the address on file, which is the old one, so that's connected. I'll cancel that card and reissue to your new address once you give it to me."),
            ("CUSTOMER", "That makes sense. The new address is fourteen twenty Weston Avenue, apartment three B, Columbus Ohio, four three two one five."),
            ("AGENT", "Updated. The new card will arrive in five to seven business days to the Weston Avenue address, and I've cancelled the one that went astray."),
            ("CUSTOMER", "Can I use the old card until then?"),
            ("AGENT", "Yes, until it expires on the thirty-first. After that there'd be a gap of a couple of days, so I can expedite the new one for no charge if you'd like."),
            ("CUSTOMER", "Yes please, expedite it."),
            ("AGENT", "Done, two business days. Your statements and all mail will now go to the new address from the next cycle."),
            ("CUSTOMER", "Perfect, thanks."),
        ],
    },
    {
        "id": "CALL-0010",
        "queue": "general",
        "agent": "A-1002",
        "turns": [
            ("AGENT", "Thank you for calling, this is Bianca."),
            ("CUSTOMER", "Hi, is this the business lending department?"),
            ("AGENT", "No, you've reached personal banking. Business lending is a different team, I can transfer you."),
            ("CUSTOMER", "Yes please."),
            ("AGENT", "Transferring you now, hold please."),
        ],
    },
    {
        "id": "CALL-0011",
        "queue": "general",
        "agent": "A-1002",
        "turns": [
            ("AGENT", "Thank you for calling, this is Bianca. Hello?"),
            ("CUSTOMER", "Hello?"),
            ("AGENT", "Hello, can you hear me?"),
        ],
    },
    {
        "id": "CALL-0012",
        "queue": "retention",
        "agent": "A-5500",
        "turns": [
            ("AGENT", "Thank you for calling, this is Grace. Can I take your name?"),
            ("CUSTOMER", "David Osei. I want to close my savings account."),
            ("AGENT", "I can help with that. Can you verify the last four and your date of birth?"),
            ("CUSTOMER", "Five five zero nine, May twelfth nineteen eighty."),
            ("AGENT", "Thank you. May I ask what's prompting the closure?"),
            ("CUSTOMER", "Your rate is point six five percent. The online bank I looked at is paying four point two. I've got thirty-one thousand sitting there earning nothing."),
            ("AGENT", "That's a real difference and I'm not going to argue with the maths. I'd point out we have a high-yield savings product at three point nine percent that isn't the one you're in, and a twelve-month CD at four point three five."),
            ("CUSTOMER", "Nobody has ever mentioned that to me in six years."),
            ("AGENT", "That's a fair criticism. Would you like me to walk through either of them, or would you still rather close?"),
            ("CUSTOMER", "Tell me about the high-yield one. I'd rather not move banks if I don't have to."),
            ("AGENT", "Three point nine percent variable, no minimum, no monthly fee, same online access, and I can move the thirty-one thousand across today with no paperwork."),
            ("CUSTOMER", "Alright, do that. But I'm going to check the rate in three months."),
            ("AGENT", "That's reasonable. Transfer done, and I've set an annual rate review note on your profile so someone looks at this with you proactively."),
        ],
    },
]
